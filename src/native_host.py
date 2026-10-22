"""Chrome Native Messaging host: the extension's 「開啟」 button opens the desktop window.

Chrome starts this process per message (stdio, 4-byte little-endian length + JSON). It only accepts
{"action": "open"}; it never runs a task, so the button cannot trigger ChatGPT actions.
Standard library only: Chrome starts it from an arbitrary working directory.
"""
import ctypes
import json
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOST_NAME = 'com.cth.gpt_image_producer'
WINDOW_TITLE = 'GPT 圖片產生器'
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
SW_RESTORE = 9


def read_message(stream):
    header = stream.read(4)
    if len(header) != 4:
        return None
    size = struct.unpack('<I', header)[0]
    if size > 4096:
        return None
    return json.loads(stream.read(size).decode('utf-8'))


def write_message(stream, value):
    data = json.dumps(value).encode('utf-8')
    stream.write(struct.pack('<I', len(data)) + data)
    stream.flush()


def existing_window():
    # Tk's top-level frame class; title is set by the GUI.
    return ctypes.windll.user32.FindWindowW('TkTopLevel', WINDOW_TITLE)


def open_gui(find=existing_window, popen=subprocess.Popen):
    hwnd = find()
    if hwnd:
        user32 = ctypes.windll.user32
        user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        return 'focused'
    pythonw = Path(sys.executable).with_name('pythonw.exe')
    command = [str(pythonw), str(ROOT / 'src' / 'main.py')]
    flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    try:
        # Chrome may place hosts in a job that is killed when the host exits; the GUI must outlive it.
        popen(command, cwd=ROOT, creationflags=flags | CREATE_BREAKAWAY_FROM_JOB, close_fds=True,
              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        popen(command, cwd=ROOT, creationflags=flags, close_fds=True,
              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return 'launched'


def main(stdin=None, stdout=None):
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout.buffer
    try:
        message = read_message(stdin)
        if not isinstance(message, dict) or message.get('action') != 'open':
            write_message(stdout, {'ok': False, 'error': 'unknown_action'})
            return 1
        write_message(stdout, {'ok': True, 'result': open_gui()})
        return 0
    except Exception as exc:  # Reply with the type only; never echo arbitrary data.
        write_message(stdout, {'ok': False, 'error': type(exc).__name__})
        return 1


def manifest(host_path, extension_id):
    return {'name': HOST_NAME, 'description': 'Open the desktop window',
            'path': str(host_path), 'type': 'stdio',
            'allowed_origins': [f'chrome-extension://{extension_id}/']}


if __name__ == '__main__':
    raise SystemExit(main())
