using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

namespace TrpgStudioLauncher
{
    static class Program
    {
        [STAThread]
        static void Main()
        {
            string baseDir = AppDomain.CurrentDomain.BaseDirectory;
            string scriptPath = Path.Combine(baseDir, "launch_studio.py");
            if (!File.Exists(scriptPath))
            {
                MessageBox.Show(
                    "未在程序目录中找到 launch_studio.py 启动脚本。\n请确认您已完整解压整个《Trpg is all you need》文件夹，不要单独把 .exe 拖出目录运行。",
                    "Trpg is all you need",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Warning
                );
                return;
            }

            string parentDir = Directory.GetParent(baseDir.TrimEnd('\\', '/')) != null
                ? Directory.GetParent(baseDir.TrimEnd('\\', '/')).FullName
                : baseDir;

            string[] candidates = new string[]
            {
                Path.Combine(baseDir, "runtime", "pythonw.exe"),
                Path.Combine(baseDir, "runtime", "python.exe"),
                Path.Combine(parentDir, "qq-trpg-mcp", ".venv", "Scripts", "pythonw.exe"),
                Path.Combine(parentDir, "qq-trpg-mcp", ".venv", "Scripts", "python.exe"),
                Path.Combine(baseDir, ".venv", "Scripts", "pythonw.exe"),
                Path.Combine(baseDir, ".venv", "Scripts", "python.exe")
            };

            string chosenPy = null;
            foreach (string c in candidates)
            {
                if (File.Exists(c))
                {
                    chosenPy = c;
                    break;
                }
            }

            if (chosenPy == null)
            {
                // Fallback to system PATH pythonw / python
                string pathEnv = Environment.GetEnvironmentVariable("PATH") ?? "";
                foreach (string seg in pathEnv.Split(';'))
                {
                    string cleanSeg = seg.Trim();
                    if (string.IsNullOrEmpty(cleanSeg)) continue;
                    try
                    {
                        string pw = Path.Combine(cleanSeg, "pythonw.exe");
                        if (File.Exists(pw)) { chosenPy = pw; break; }
                        string p = Path.Combine(cleanSeg, "python.exe");
                        if (File.Exists(p)) { chosenPy = p; break; }
                    }
                    catch { }
                }
            }

            if (chosenPy == null)
            {
                MessageBox.Show(
                    "未检测到内置免安装运行时（runtime\\pythonw.exe）或本机 Python 环境。\n\n" +
                    "• 若您是从朋友处获取的压缩包，请确认使用的是由 build_portable_release.py 打包的「免装 Python 绿色完整版」；\n" +
                    "• 若您是开发者从源码仓库拉取，请先配置 Python 3.11+ 环境或运行 build_portable_release.py 生成便携版。",
                    "Trpg is all you need — 运行环境提示",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Information
                );
                return;
            }

            try
            {
                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = chosenPy;
                psi.Arguments = "\"" + scriptPath + "\"";
                psi.WorkingDirectory = baseDir;
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.WindowStyle = ProcessWindowStyle.Hidden;
                Process.Start(psi);
            }
            catch (Exception ex)
            {
                MessageBox.Show(
                    "启动后台引擎失败：" + ex.Message,
                    "Trpg is all you need",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
            }
        }
    }
}
