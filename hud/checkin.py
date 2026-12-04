# -*- coding: utf-8 -*-
"""JM 每日签到：登录成功后自动签到，状态持久化到 .hud/checkin.json。

移动端 `POST /daily_chk` 有个坑：签到成功和「今天已签到」都会返回
``{"code":200,"data":[]}``，jmcomic 的 ``JmApiResp.res_data`` 会把空数组当
base64 密文去解码，直接抛 ``TypeError: argument should be a bytes-like object``。
所以这里不再依赖 ``client.daily_checkin()``，改成自己发请求、自己解释响应：

- data 是字符串：解密后按 msg 判断（含 Jcoin/EXP/成功 → 成功；含「已签到」→ 已签）；
- data 是空数组/空值：说明服务端受理了，但没给明细；这时用网页端
  `/ajax/user_daily_event` 的 ``dateArray`` 进行权威核对（网页不可达就不下结论，
  状态记为已提交，绝不谎报成功）。
- 移动端整条链路失败时，再尝试网页端签到（`WebCheckin`）兜底。
"""
import json
import logging
import os
import threading
import time
from datetime import date
from pathlib import Path

LOG = logging.getLogger("jmhud.checkin")

ALREADY_KEYWORDS = ("已经签到", "已签到", "已經簽到", "已完成", "簽到過了", "签到过了")
SUCCESS_KEYWORDS = ("Jcoin", "EXP", "成功")


class CheckinError(ValueError):
    """签到失败（可直接作为 HTTP 400 返回给前端）。"""


class CheckinManager:
    """管理签到开关、当天去重和签到结果。

    只负责调用客户端签到接口，不关心账号密码和登录流程；
    客户端由外部 provider 提供，保证 HUD 能复用当前登录态。
    """

    def __init__(self, state_dir, client_provider, *, web=None, min_retry=600):
        self.path = Path(state_dir) / "checkin.json"
        self.client_provider = client_provider
        self.web = web
        self.min_retry = int(min_retry)
        self._lock = threading.RLock()
        self._busy = False
        self._data = self._load()

    # ---------- 状态 / 持久化

    def _load(self):
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def _save_locked(self):
        payload = dict(self._data)
        payload["updated_at"] = time.time()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name("%s.%d.tmp" % (self.path.name, os.getpid()))
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            os.replace(tmp, self.path)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass

    def status(self):
        with self._lock:
            data = dict(self._data)
            busy = self._busy
        try:
            at = float(data.get("at") or 0)
        except (TypeError, ValueError):
            at = 0
        return {
            "auto": bool(data.get("auto", True)),
            "state": str(data.get("state") or "idle"),
            "message": str(data.get("message") or ""),
            "at": at,
            "date": str(data.get("date") or ""),
            "user_id": str(data.get("user_id") or ""),
            "today": date.today().isoformat(),
            "busy": busy,
            "verified": bool(data.get("verified", False)),
            "source": str(data.get("source") or ""),
        }

    def set_auto(self, enabled):
        with self._lock:
            self._data["auto"] = bool(enabled)
            self._save_locked()
        LOG.info("自动签到开关: %s", bool(enabled))
        return self.status()

    def reset(self):
        """退出/清除账号时重置展示状态，保留自动签到开关。"""
        with self._lock:
            self._data.update({
                "state": "idle", "message": "", "at": 0,
                "date": "", "user_id": "", "verified": False, "source": "",
            })
            self._save_locked()
        return self.status()

    # ---------- 执行

    def _same_day_success(self, user_id):
        with self._lock:
            data = dict(self._data)
        return (
            data.get("date") == date.today().isoformat()
            and str(data.get("user_id") or "") == str(user_id)
            and data.get("state") in ("ok", "already")
        )

    def _recent_error(self, user_id):
        with self._lock:
            data = dict(self._data)
        if data.get("state") != "error":
            return False
        if str(data.get("user_id") or "") != str(user_id):
            return False
        try:
            at = float(data.get("at") or 0)
        except (TypeError, ValueError):
            return False
        return time.time() - at < self.min_retry

    # ---------- 移动端

    @staticmethod
    def _decode_msg(resp):
        """把 /daily_chk 的 data 解释成字典；解不出来就返回空字典。"""
        payload = resp.json()
        data = payload.get("data")
        if not isinstance(data, str) or not data:
            return {}
        try:
            from jmcomic.jm_toolkit import JmCryptoTool
            plain = JmCryptoTool.decode_resp_data(data, resp.ts)
            info = json.loads(plain) if plain else {}
        except Exception:  # noqa: BLE001
            LOG.info("签到响应解密失败，按已受理处理", exc_info=True)
            return {}
        return info if isinstance(info, dict) else {}

    def _api_sign(self, client, user_id):
        """走移动端 /daily_chk；返回 (state, message, verified, uncertain)。"""
        daily = client.get_daily(user_id)
        data = daily.res_data
        daily_id = ""
        if isinstance(data, dict):
            daily_id = str(data.get("daily_id") or "")
        if not daily_id:
            raise CheckinError("签到失败：签到信息里没有 daily_id")

        resp = client.req_api(client.API_DAILY_CHK, get=False,
                              data={"user_id": user_id, "daily_id": daily_id})
        payload = resp.json()
        code = payload.get("code")
        if code != 200:
            error = payload.get("errorMsg") or payload.get("msg") or code
            raise CheckinError("签到失败：%s" % error)

        info = self._decode_msg(resp)
        msg = str(info.get("msg") or "")
        if any(word in msg for word in ALREADY_KEYWORDS):
            return ("already", msg, True, False)
        if any(word in msg for word in SUCCESS_KEYWORDS):
            return ("ok", msg, True, False)
        # data 为空（或解不出 msg）：服务端受理了，但没有明细，需要网页核对。
        return ("ok", "", False, True)

    # ---------- 网页端

    def _web_signed(self):
        if self.web is None:
            return None
        try:
            return self.web.signed_today()
        except Exception:  # noqa: BLE001
            LOG.info("网页签到核对异常", exc_info=True)
            return None

    def _web_sign(self):
        if self.web is None:
            return None
        try:
            return self.web.sign()
        except Exception:  # noqa: BLE001
            LOG.info("网页签到兜底异常", exc_info=True)
            return None

    # ---------- 主流程

    def run(self, user_id, force=False):
        """执行签到；返回 status + performed/skipped。

        - 当天已签到：不重复请求，返回 performed=False。
        - 自动签到关闭且未 force：不请求。
        - 上次失败未满 min_retry 且未 force：不请求，避免登录重试时反复打接口。
        """
        user_id = str(user_id or "").strip()
        if not user_id:
            raise CheckinError("缺少账号 UID，无法签到")
        if self._same_day_success(user_id):
            return dict(self.status(), performed=False, skipped="今天已签到")
        with self._lock:
            if self._busy:
                raise CheckinError("签到正在进行，请稍候")
            if not force and not bool(self._data.get("auto", True)):
                return dict(self.status(), performed=False, skipped="自动签到未开启")
        if not force and self._recent_error(user_id):
            return dict(self.status(), performed=False, skipped="上次签到失败，稍后再试")
        with self._lock:
            if self._busy:
                raise CheckinError("签到正在进行，请稍候")
            self._busy = True
        # 从置 busy 开始就必须保证收尾：否则一次落盘失败会让 busy 永远为 True，
        # 之后本进程的所有手动/自动签到都只能重启 HUD 才能恢复。
        try:
            try:
                with self._lock:
                    self._data.update({
                        "state": "running",
                        "message": "正在签到…",
                        "user_id": user_id,
                        "date": date.today().isoformat(),
                    })
                    self._save_locked()
            except OSError as exc:
                LOG.warning("签到状态写入失败", exc_info=True)
                raise CheckinError("签到状态写入失败，请检查磁盘空间或目录权限") from exc
            try:
                state, message, verified, uncertain, source = self._perform(user_id)
            except Exception as exc:  # noqa: BLE001
                message = str(exc) or type(exc).__name__
                with self._lock:
                    self._data.update({
                        "state": "error",
                        "message": message,
                        "at": time.time(),
                        "date": date.today().isoformat(),
                        "user_id": user_id,
                        "verified": False,
                        "source": "",
                    })
                    try:
                        self._save_locked()
                    except OSError:
                        LOG.warning("签到失败状态写入失败", exc_info=True)
                raise CheckinError(message) from exc
            try:
                with self._lock:
                    self._data.update({
                        "state": state,
                        "message": message,
                        "at": time.time(),
                        "date": date.today().isoformat(),
                        "user_id": user_id,
                        "verified": verified,
                        "source": source,
                    })
                    self._save_locked()
            except OSError as exc:
                LOG.warning("签到结果写入失败", exc_info=True)
                raise CheckinError("签到结果写入失败，请检查磁盘空间或目录权限") from exc
        finally:
            with self._lock:
                self._busy = False
        LOG.info("签到结果 uid=%s state=%s verified=%s source=%s message=%s",
                 user_id, state, verified, source, message)
        return dict(self.status(), performed=True, skipped="")

    def _perform(self, user_id):
        """返回 (state, message, verified, uncertain, source)。"""
        state = message = ""
        verified = False
        uncertain = False
        source = ""
        try:
            client = self.client_provider()
            state, message, verified, uncertain = self._api_sign(client, user_id)
            source = "api"
        except Exception as exc:  # noqa: BLE001
            LOG.info("移动端签到失败，尝试网页端兜底: %s", exc)
            web = self._web_sign()
            if web is None:
                raise
            state, message = web
            verified = True
            uncertain = False
            source = "web"

        if uncertain:
            signed = self._web_signed()
            if signed is True:
                verified = True
                source = "api+web"
                message = "签到成功（网页已核对）"
            elif signed is False:
                LOG.warning("接口返回空数据，但网页显示今天仍未签到，尝试网页签到")
                web = self._web_sign()
                if web is not None:
                    state, message = web
                    source = "web"
                    verified = True
                else:
                    message = "签到请求已提交，但网页显示今天仍未签到"
            else:
                message = "签到请求已提交（接口返回空数据，通常是已签到）"
        if not message:
            message = "签到成功" if state == "ok" else "今天已经签到过了"
        return state, message, verified, uncertain, source
