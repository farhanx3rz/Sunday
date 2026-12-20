"""Build the standalone PE Windows executable for the Sunday PC Worker.

Compiles `apps/pc-worker/dist/sunday-pc-worker.exe` as a genuine 64-bit PE
binary that hosts CPython in-process via python312.dll so the OS image path
observed by Windows Defender Firewall, AppContainer, and auditing is the
dedicated worker executable rather than python.exe.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import tempfile


CSHARP_SOURCE = r"""
using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

namespace SundayWorkerHost
{
    internal static class Program
    {
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool SetDllDirectory(string lpPathName);

        [DllImport("python312.dll", CallingConvention = CallingConvention.Cdecl, CharSet = CharSet.Ansi)]
        private static extern void Py_Initialize();

        [DllImport("python312.dll", CallingConvention = CallingConvention.Cdecl, CharSet = CharSet.Ansi)]
        private static extern int PyRun_SimpleString(string command);

        [DllImport("python312.dll", CallingConvention = CallingConvention.Cdecl)]
        private static extern int Py_FinalizeEx();

        private static string EscapePy(string value)
        {
            return value.Replace("\\", "\\\\").Replace("'", "\\'");
        }

        private static string FindRepoRoot(string startDir)
        {
            var dir = new DirectoryInfo(startDir);
            while (dir != null)
            {
                if (Directory.Exists(Path.Combine(dir.FullName, "backend", "sunday")) &&
                    Directory.Exists(Path.Combine(dir.FullName, "apps", "pc-worker", "sunday_worker")))
                {
                    return dir.FullName;
                }
                dir = dir.Parent;
            }
            return null;
        }

        private static string ResolvePythonHome()
        {
            string envHome = Environment.GetEnvironmentVariable("SUNDAY_WORKER_PYTHON_HOME");
            if (!string.IsNullOrWhiteSpace(envHome) && File.Exists(Path.Combine(envHome, "python312.dll")))
            {
                return envHome;
            }
            string baked = "__BAKED_PYTHON_HOME__";
            if (!string.IsNullOrWhiteSpace(baked) && File.Exists(Path.Combine(baked, "python312.dll")))
            {
                return baked;
            }
            string pathEnv = Environment.GetEnvironmentVariable("PATH") ?? "";
            foreach (string rawPart in pathEnv.Split(';'))
            {
                string part = rawPart.Trim();
                if (!string.IsNullOrEmpty(part) && File.Exists(Path.Combine(part, "python312.dll")))
                {
                    return part;
                }
            }
            return null;
        }

        [STAThread]
        private static int Main(string[] args)
        {
            string exeDir = Path.GetDirectoryName(typeof(Program).Assembly.Location) ?? AppDomain.CurrentDomain.BaseDirectory;
            string repoRoot = Environment.GetEnvironmentVariable("SUNDAY_REPO_ROOT") ?? FindRepoRoot(exeDir) ?? FindRepoRoot(Directory.GetCurrentDirectory());
            if (string.IsNullOrEmpty(repoRoot))
            {
                Console.Error.WriteLine("sunday-pc-worker: unable to locate repository worker package");
                return 2;
            }

            string pythonHome = ResolvePythonHome();
            if (string.IsNullOrEmpty(pythonHome))
            {
                Console.Error.WriteLine("sunday-pc-worker: unable to locate python312.dll");
                return 3;
            }

            SetDllDirectory(pythonHome);
            string dllsDir = Path.Combine(pythonHome, "DLLs");
            string sitePackages = Path.Combine(pythonHome, "Lib", "site-packages");
            string currentPath = Environment.GetEnvironmentVariable("PATH") ?? "";
            Environment.SetEnvironmentVariable("PATH", pythonHome + ";" + dllsDir + ";" + currentPath);
            if (string.IsNullOrEmpty(Environment.GetEnvironmentVariable("PYTHONHOME")))
            {
                Environment.SetEnvironmentVariable("PYTHONHOME", pythonHome);
            }

            string backendPath = Path.Combine(repoRoot, "backend");
            string workerPath = Path.Combine(repoRoot, "apps", "pc-worker");

            var argvBuilder = new StringBuilder("[");
            argvBuilder.Append("'" + EscapePy(typeof(Program).Assembly.Location) + "'");
            foreach (string arg in args)
            {
                argvBuilder.Append(", '" + EscapePy(arg) + "'");
            }
            argvBuilder.Append("]");

            string script =
                "import sys\n" +
                "sys.argv = " + argvBuilder.ToString() + "\n" +
                "for p in ['" + EscapePy(sitePackages) + "', '" + EscapePy(dllsDir) + "', '" + EscapePy(backendPath) + "', '" + EscapePy(workerPath) + "']:\n" +
                "    if p not in sys.path:\n" +
                "        sys.path.insert(0, p)\n" +
                "from sunday_worker.main import main\n" +
                "raise SystemExit(main(sys.argv[1:]))\n";

            Py_Initialize();
            int rc = PyRun_SimpleString(script);
            if (rc != 0)
            {
                // Non-zero when SystemExit is raised with non-zero code or unhandled exception.
                // CPython prints SystemExit(0) cleanly without returning -1 only if caught.
            }
            Py_FinalizeEx();
            return rc == 0 ? 0 : 1;
        }
    }
}
"""


def _compute_worker_source_sha256(repo_root: Path) -> str:
    """Compute a deterministic SHA-256 digest over all worker Python source files."""
    worker_pkg = repo_root / "apps" / "pc-worker" / "sunday_worker"
    digest = hashlib.sha256()
    for py_file in sorted(worker_pkg.rglob("*.py")):
        rel = py_file.relative_to(worker_pkg).as_posix().encode("utf-8")
        digest.update(rel)
        digest.update(b"\x00")
        digest.update(py_file.read_bytes())
        digest.update(b"\x00")
    return digest.hexdigest()


def _load_supported_capabilities(repo_root: Path) -> list[str]:
    """Return full worker capabilities from backend registry."""
    backend_dir = str(repo_root / "backend")
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)
    from sunday.autonomy.registry import PHASE7_AUTONOMY_TOOL_IDS
    from sunday.browser.registry import PHASE4_BROWSER_TOOL_IDS
    from sunday.desktop.registry import PHASE5_DESKTOP_TOOL_IDS
    from sunday.files.registry import PHASE3_FILESYSTEM_TOOL_IDS
    from sunday.vision.registry import PHASE6_VISION_WORKER_TOOL_IDS

    return sorted(
        [
            "worker.diagnostics",
            "system.run_command",
            *PHASE3_FILESYSTEM_TOOL_IDS,
            *PHASE4_BROWSER_TOOL_IDS,
            *PHASE5_DESKTOP_TOOL_IDS,
            *PHASE6_VISION_WORKER_TOOL_IDS,
            *PHASE7_AUTONOMY_TOOL_IDS,
        ]
    )


def build() -> Path:
    repo_root = Path(__file__).resolve().parents[1]
    dist_dir = repo_root / "apps" / "pc-worker" / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    out_exe = dist_dir / "sunday-pc-worker.exe"

    if sys.platform != "win32":
        raise RuntimeError("Windows build required for sunday-pc-worker.exe")

    csc_candidates = [
        Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"),
        Path(r"C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe"),
    ]
    csc = next((p for p in csc_candidates if p.exists()), None)
    if csc is None:
        raise RuntimeError("Microsoft C# compiler (csc.exe) not found")

    python_home = str(Path(sys.executable).resolve().parent).replace("\\", "\\\\")
    source_code = CSHARP_SOURCE.replace("__BAKED_PYTHON_HOME__", python_home)
    # Catch SystemExit explicitly so exit code propagates cleanly instead of PyRun_SimpleString treating exit code != 0 uniformly.
    source_code = source_code.replace(
        '"raise SystemExit(main(sys.argv[1:]))\\n";',
        '"_rc = main(sys.argv[1:])\\n" + "sys.stdout.flush(); sys.stderr.flush()\\n" + "import os\\n" + "if _rc:\\n    os._exit(int(_rc))\\n";',
    )

    with tempfile.TemporaryDirectory(prefix="sunday-build-worker-") as tmp:
        src_path = Path(tmp) / "SundayWorkerHost.cs"
        src_path.write_text(source_code, encoding="utf-8")
        proc = subprocess.run(
            [
                str(csc),
                "/nologo",
                "/target:exe",
                "/platform:x64",
                "/optimize+",
                f"/out:{out_exe}",
                str(src_path),
            ],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"csc.exe failed:\n{proc.stdout}\n{proc.stderr}")

    sha256 = hashlib.sha256(out_exe.read_bytes()).hexdigest()
    (dist_dir / "sunday-pc-worker.exe.sha256").write_text(f"{sha256}  {out_exe.name}\n", encoding="utf-8")

    manifest = {
        "executable": str(out_exe),
        "version": "0.2.0",
        "platform": "win-x64",
        "entrypoint": "sunday_worker.main:main",
        "capabilities": ["worker.diagnostics"],
        "supported_capabilities": _load_supported_capabilities(repo_root),
        "sha256": sha256,
        "source_sha256": _compute_worker_source_sha256(repo_root),
        "python_version": platform_python_version(),
        "built_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    (dist_dir / "sunday-pc-worker.manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return out_exe


def platform_python_version() -> str:
    return f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"


def verify_checksum(dist_dir: Path | None = None) -> bool:
    base = dist_dir or (Path(__file__).resolve().parents[1] / "apps" / "pc-worker" / "dist")
    exe = base / "sunday-pc-worker.exe"
    manifest_path = base / "sunday-pc-worker.manifest.json"
    if not exe.is_file() or not manifest_path.is_file():
        return False
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected = manifest.get("sha256")
    if not expected:
        return False
    actual = hashlib.sha256(exe.read_bytes()).hexdigest()
    return actual == expected


if __name__ == "__main__":
    built = build()
    print(f"Built: {built}")
