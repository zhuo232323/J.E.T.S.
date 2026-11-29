using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

internal static class Program
{
    [STAThread]
    private static void Main()
    {
        string root = AppDomain.CurrentDomain.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar);
        string cmd = Path.Combine(root, @"hud\start-hud.cmd");
        if (!File.Exists(cmd))
        {
            MessageBox.Show(
                "请把 JMComicHUD.exe 放在 JMComic 项目根目录。\n需要 hud\\start-hud.cmd 和 .venv。",
                "JMComic HUD", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }

        try
        {
            Process.Start(new ProcessStartInfo
            {
                FileName = Path.Combine(Environment.SystemDirectory, "cmd.exe"),
                Arguments = "/c \"" + cmd + "\"",
                WorkingDirectory = root,
                UseShellExecute = true,
            });
        }
        catch (Exception ex)
        {
            MessageBox.Show(ex.Message, "JMComic HUD", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }
}
