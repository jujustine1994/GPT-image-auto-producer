import io
import json
import struct
from unittest.mock import Mock, patch

import native_host


def framed(value):
    data = json.dumps(value).encode('utf-8')
    return io.BytesIO(struct.pack('<I', len(data)) + data)


def reply(stream):
    raw = stream.getvalue()
    return json.loads(raw[4:4 + struct.unpack('<I', raw[:4])[0]])


def test_open_launches_gui_detached_when_no_window():
    out = io.BytesIO()
    popen = Mock()
    assert native_host.open_gui(find=lambda: 0, popen=popen) == 'launched'
    command = popen.call_args.args[0]
    assert command[0].lower().endswith('pythonw.exe')
    assert command[1].endswith('main.py')
    assert popen.call_args.kwargs['creationflags'] & native_host.DETACHED_PROCESS
    with patch.object(native_host, 'open_gui', return_value='launched'):
        assert native_host.main(framed({'action': 'open'}), out) == 0
    assert reply(out) == {'ok': True, 'result': 'launched'}


def test_existing_window_is_focused_not_duplicated():
    popen = Mock()
    with patch.object(native_host.ctypes, 'windll', Mock(), create=True):
        assert native_host.open_gui(find=lambda: 42, popen=popen) == 'focused'
    popen.assert_not_called()


def test_unknown_action_is_rejected():
    out = io.BytesIO()
    with patch.object(native_host, 'open_gui') as open_gui:
        assert native_host.main(framed({'action': 'run'}), out) == 1
    open_gui.assert_not_called()
    assert reply(out) == {'ok': False, 'error': 'unknown_action'}


def test_manifest_allows_only_this_extension():
    data = native_host.manifest('C:/x/host.bat', 'a' * 32)
    assert data['allowed_origins'] == ['chrome-extension://' + 'a' * 32 + '/']
