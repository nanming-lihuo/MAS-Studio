"""Convert passive Office originals to PDF on demand, without rewriting the original."""

import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET


def presentation_environment():
    """Report detected host tools; discovery is never a rendering test."""
    from importlib.util import find_spec

    office_registered = False
    if os.name == 'nt':
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, 'PowerPoint.Application'):
                office_registered = True
        except OSError:
            pass
    soffice = shutil.which('soffice')
    return {
        'host_only': True,
        'automatic_install': False,
        'authoring': {'python_pptx_detected': find_spec('pptx') is not None,
                      'verified': False},
        'renderers': {
            'libreoffice': {'detected': bool(soffice), 'path': soffice, 'verified': False},
            'powerpoint': {'detected': office_registered, 'verified': False},
        },
        'note': '发现软件或库不代表制作、字体和逐页渲染已通过；须对实际 PPTX 单独试跑。',
    }


def check_package(blob, *, for_render=False):
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        entries = archive.infolist()
        if (
            len(entries) > 3000
            or sum(entry.file_size for entry in entries) > 50_000_000
        ):
            raise ValueError("Office 文档解压后内容过大")
        if not for_render:
            return
        for entry in entries:
            name = entry.filename.lower()
            printer_settings = re.fullmatch(
                r"(ppt|word)/printersettings/printersettings\d+\.bin", name
            )
            if (
                "vbaproject" in name
                or "/activex/" in name
                or (name.endswith(".bin") and not printer_settings)
                or name.endswith((".exe", ".docm", ".xlsm", ".pptm"))
            ):
                raise ValueError("带宏、ActiveX 或二进制嵌入对象的文档须先导出为 PDF")
            if name.endswith(".rels"):
                data = archive.read(entry)
                if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
                    raise ValueError("Office 关系文件包含不支持的 XML 声明")
                for link in ET.fromstring(data):
                    if link.get(
                        "TargetMode", ""
                    ).lower() == "external" and not link.get("Type", "").endswith(
                        "/hyperlink"
                    ):
                        raise ValueError("资料包含外部链接资源，请在原电脑导出为 PDF")


def cleanup_office(identity_path, started):
    import psutil

    try:
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        process = psutil.Process(identity["pid"])
        if (
            process.create_time() != identity["created_at"]
            or identity["created_at"] < started
            or process.name().lower() not in {"winword.exe", "powerpnt.exe"}
        ):
            return
        process.kill()
        process.wait(timeout=5)
    except (OSError, ValueError, KeyError, TypeError, psutil.Error):
        return


def newly_started_office(existing, process_name, started):
    """Identify one new automation process before COM window access can fail."""
    import psutil

    matches = []
    for process in psutil.process_iter():
        try:
            if (process.pid not in existing
                    and process.name().lower() == process_name
                    and process.create_time() >= started - 1
                    and any('-embedding' in part.lower() for part in process.cmdline())):
                matches.append(process)
        except (psutil.Error, OSError):
            continue
    return matches[0] if len(matches) == 1 else None


@lru_cache(maxsize=3)
def as_pdf(path, stat_key):
    # The cache retains at most three converted PDFs. Its key includes the source
    # revision's filesystem identity; original files remain separate and untouched.
    with Path(path).open("rb") as stream:
        blob = stream.read(10_000_001)
    if len(blob) > 10_000_000:
        raise ValueError("单份资料最多 10 MB")
    check_package(blob, for_render=True)
    with TemporaryDirectory(prefix="mas-office-") as temporary:
        folder = Path(temporary)
        source = folder / ("source" + Path(path).suffix.lower())
        output = folder / "source.pdf"
        identity = folder / "office-instance.json"
        source.write_bytes(blob)
        if soffice := shutil.which("soffice"):
            command = [
                soffice,
                f"-env:UserInstallation={(folder / 'profile').as_uri()}",
                "--headless",
                "--convert-to",
                "pdf",
                "--outdir",
                str(folder),
                str(source),
            ]
        elif os.name == "nt":
            command = [
                sys.executable,
                str(Path(__file__).resolve()),
                str(source),
                str(output),
                str(identity),
            ]
        else:
            raise ValueError(
                "此电脑未配置 Office 原页渲染器。可安装 LibreOffice 或上传导出的 PDF"
            )
        started = time.time()
        try:
            result = subprocess.run(
                command,
                timeout=40,
                capture_output=True,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        finally:
            cleanup_office(identity, started)
        if not output.is_file() or result.returncode:
            if result.returncode == 3:
                raise ValueError(
                    "PowerPoint 正在使用中。关闭 PowerPoint 后重试，或直接上传导出的 PDF"
                )
            if result.returncode == 4:
                raise ValueError(
                    "PowerPoint 当前拒绝后台转换；可稍后重试、配置 LibreOffice，或上传导出的 PDF"
                )
            raise ValueError(
                "Office 原页转换失败。请检查本机 Microsoft Office 或 LibreOffice，或上传导出的 PDF"
            )
        with output.open("rb") as stream:
            converted = stream.read(12_000_001)
        if len(converted) > 12_000_000:
            raise ValueError("Office 渲染结果过大，请拆分文档后重试")
        return converted


def export_office(source, output, identity_path):
    import psutil
    import win32process
    from win32com.client import DispatchEx, GetActiveObject
    from pywintypes import com_error

    word = source.lower().endswith(".docx")
    app_id = "Word.Application" if word else "PowerPoint.Application"
    if not word:
        try:
            GetActiveObject(app_id)
        except com_error:
            pass
        else:
            return 3
    process_name = "winword.exe" if word else "powerpnt.exe"
    existing = {
        p.pid for p in psutil.process_iter() if p.name().lower() == process_name
    }
    started = time.time()
    app = DispatchEx(app_id)
    document = None
    probe = None
    owns_instance = False
    early_pid = None
    try:
        app.AutomationSecurity = 3
        if not word:
            # PowerPoint may reject window access immediately after launch.
            # Record a unique new automation process before asking COM for its
            # handle so the parent can clean it up on that failure path.
            process = newly_started_office(existing, process_name, started)
            if process:
                owns_instance = True
                early_pid = process.pid
                Path(identity_path).write_text(
                    json.dumps({'pid': process.pid, 'created_at': process.create_time()}),
                    encoding='utf-8',
                )
        if word:
            app.DisplayAlerts = 0
            probe = app.Documents.Add()
            handle = probe.Windows(1).Hwnd
        else:
            probe = app.Presentations.Add(-1)
            for attempt in range(12):
                try:
                    handle = probe.Windows(1).HWND
                    break
                except com_error as error:
                    # A freshly launched Office COM server can temporarily
                    # reject calls before its first window is ready.
                    if error.hresult not in {-2147418111, -2147417846} or attempt == 11:
                        raise
                    time.sleep(0.25)
        if callable(handle):
            handle = handle()
        _, pid = win32process.GetWindowThreadProcessId(handle)
        process = psutil.Process(pid)
        if (pid in existing or process.name().lower() != process_name
                or (early_pid is not None and pid != early_pid)):
            owns_instance = False
            raise ValueError("无法确认独立的 Office 转换进程，请先导出为 PDF")
        owns_instance = True
        Path(identity_path).write_text(
            json.dumps({"pid": process.pid, "created_at": process.create_time()}),
            encoding="utf-8",
        )
        if word:
            probe.Close(False)
        else:
            probe.Close()
        probe = None
        if word:
            app.Options.UpdateLinksAtOpen = False
            app.Options.UpdateFieldsAtPrint = False
            document = app.Documents.Open(
                source,
                ConfirmConversions=False,
                ReadOnly=True,
                AddToRecentFiles=False,
                Visible=False,
            )
            document.ExportAsFixedFormat(output, 17)
        else:
            app.AutomationSecurity = 3
            app.DisplayAlerts = 1
            document = app.Presentations.Open(source, -1, 0, 0)
            document.SaveAs(output, 32)
    finally:
        if probe is not None:
            try:
                if word:
                    probe.Close(False)
                else:
                    probe.Close()
            except Exception:
                pass
        if word and owns_instance:
            if document is not None:
                document.Close(False)
            app.Quit(False)
        elif owns_instance:
            if document is not None:
                document.Close()
            try:
                if app.Presentations.Count == 0:
                    app.Quit()
            except Exception:
                # The parent owns the recorded process identity and will only
                # terminate that exact process when the converter exits.
                pass
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(export_office(*sys.argv[1:]))
    except Exception as error:
        if getattr(error, 'hresult', None) in {-2147418111, -2147417846}:
            raise SystemExit(4) from None
        raise
