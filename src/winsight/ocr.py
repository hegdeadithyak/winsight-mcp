"""Read the text on screen with the OCR engine built into Windows (Windows.Media.Ocr).

For apps whose controls are invisible to UI Automation (custom-drawn UIs, some WebView or game
windows), this still finds what a person can read, with screen positions that click_at can use.
No download: Windows 10/11 ship the engine; Windows PowerShell 5.1 reaches it through WinRT."""

from __future__ import annotations

import base64
import os
import subprocess
import tempfile

SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $type) { $t = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $t.Wait(-1) | Out-Null; $t.Result }
[Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType=WindowsRuntime] | Out-Null
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync('__PATH__')) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (-not $engine) { [Console]::Out.WriteLine('ERROR no OCR language installed'); exit 2 }
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
foreach ($line in $result.Lines) {
    $x1 = 1e9; $y1 = 1e9; $x2 = 0; $y2 = 0
    foreach ($w in $line.Words) {
        $r = $w.BoundingRect
        if ($r.X -lt $x1) { $x1 = $r.X }; if ($r.Y -lt $y1) { $y1 = $r.Y }
        if ($r.X + $r.Width -gt $x2) { $x2 = $r.X + $r.Width }; if ($r.Y + $r.Height -gt $y2) { $y2 = $r.Y + $r.Height }
    }
    [Console]::Out.WriteLine(("{0:0}`t{1:0}`t{2:0}`t{3:0}`t{4}" -f $x1, $y1, ($x2 - $x1), ($y2 - $y1), $line.Text))
}
"""

MAX_SIDE = 2500  # Windows' OCR engine refuses larger images


def capture(hwnd: int):
    """The window's own pixels as a PIL image, even when other windows cover it
    (PrintWindow with full-content rendering, which also works for Chromium/WebView2 apps).
    Returns (image, left, top) in screen coordinates, or None."""
    import ctypes
    from ctypes import wintypes

    from PIL import Image

    user32, gdi32 = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")  # own copies: argtypes stay local
    H = ctypes.c_void_p
    user32.GetWindowDC.argtypes, user32.GetWindowDC.restype = [wintypes.HWND], H
    user32.ReleaseDC.argtypes = [wintypes.HWND, H]
    user32.PrintWindow.argtypes = [wintypes.HWND, H, wintypes.UINT]
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    gdi32.CreateCompatibleDC.argtypes, gdi32.CreateCompatibleDC.restype = [H], H
    gdi32.CreateCompatibleBitmap.argtypes, gdi32.CreateCompatibleBitmap.restype = (
        [H, ctypes.c_int, ctypes.c_int],
        H,
    )
    gdi32.SelectObject.argtypes, gdi32.SelectObject.restype = [H, H], H
    gdi32.DeleteObject.argtypes = [H]
    gdi32.DeleteDC.argtypes = [H]
    gdi32.GetDIBits.argtypes = [
        H,
        H,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.UINT,
    ]
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    w, h = r.right - r.left, r.bottom - r.top
    if w <= 0 or h <= 0:
        return None
    hdc = user32.GetWindowDC(hwnd)
    mem = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    old = gdi32.SelectObject(mem, bmp)
    try:
        ok = user32.PrintWindow(hwnd, mem, 2)  # 2 = PW_RENDERFULLCONTENT
        if not ok:
            return None

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD),
                ("biWidth", ctypes.c_long),
                ("biHeight", ctypes.c_long),
                ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long),
                ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD),
            ]

        info = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(info), 0)
        img = Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX", 0, 1)
    finally:
        gdi32.SelectObject(mem, old)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem)
        user32.ReleaseDC(hwnd, hdc)
    if img.convert("L").getextrema()[1] < 16:  # all black: the app doesn't render this way
        return None
    return img, r.left, r.top


def window_text(hwnd: int) -> list[tuple[str, int, int]]:
    """OCR a window: (text, x, y) per line, x/y being the line's centre in screen coordinates."""
    import ctypes

    from PIL import ImageGrab

    shot = capture(hwnd)
    if shot is None:
        if ctypes.windll.user32.GetForegroundWindow() != hwnd:
            raise RuntimeError(
                "This window can't be captured while other windows cover it. "
                "Bring it to the front (window focus) and try again."
            )
        from ctypes import wintypes

        r = wintypes.RECT()
        ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r))
        shot = (ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom), all_screens=True), r.left, r.top)
    img, left, top = shot
    return [(t, left + x + w // 2, top + y + h // 2) for t, x, y, w, h in recognize(img)]


def recognize(image) -> list[tuple[str, int, int, int, int]]:
    """OCR a PIL image. Returns (text, x, y, width, height) per line, in the image's pixels."""
    scale = 1.0
    if max(image.size) > MAX_SIDE:
        scale = MAX_SIDE / max(image.size)
        image = image.resize((round(image.width * scale), round(image.height * scale)))
    fd, path = tempfile.mkstemp(suffix=".png", prefix="winsight-ocr-")
    os.close(fd)
    try:
        image.convert("RGB").save(path)
        script = SCRIPT.replace("__PATH__", path.replace("'", "''"))
        enc = base64.b64encode(script.encode("utf-16-le")).decode()
        p = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
            capture_output=True,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    out = p.stdout.decode("utf-8", errors="replace")
    if out.startswith("ERROR"):
        raise RuntimeError(out.strip())
    lines = []
    for row in out.splitlines():
        parts = row.split("\t", 4)
        if len(parts) != 5 or not parts[4].strip():
            continue
        x, y, w, h = (round(float(v) / scale) for v in parts[:4])
        lines.append((parts[4].strip(), x, y, w, h))
    return lines
