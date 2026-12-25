from unittest.mock import AsyncMock, Mock

import pytest

from video_factory.providers import server
from video_factory.providers.wangp import WanGP


@pytest.fixture
def local(tmp_path, monkeypatch):
    config = dict(
        endpoint="http://127.0.0.1:8123/mcp",
        python="python",
        outputs=tmp_path,
        wan=tmp_path,
        runs=tmp_path,
    )
    launch = Mock()
    launch.return_value.poll.return_value = None
    monkeypatch.setattr(server.subprocess, "Popen", launch)
    stop = Mock()
    monkeypatch.setattr(server, "_stop", stop)
    monkeypatch.setattr(server, "_listening", Mock(side_effect=[False, True]))
    return config, launch, stop


@pytest.mark.parametrize("interrupt", [False, True])
def test_render_scope(local, monkeypatch, interrupt):
    config, launch, stop = local
    rpc = AsyncMock(
        side_effect=[["wangp_generate", "wangp_validate", "wangp_templates"], 1, 2]
    )
    monkeypatch.setattr("video_factory.providers.wangp.rpc", rpc)
    try:
        with server.render_server():
            launch.assert_not_called()
            assert WanGP(config).call("first") == 1
            assert WanGP(config).call("second") == 2
            launch.assert_called_once()
            assert "8123" in launch.call_args.args[0]
            stop.assert_not_called()
            if interrupt:
                raise KeyboardInterrupt
    except KeyboardInterrupt:
        assert interrupt
    stop.assert_called_once_with(launch.return_value, 8123)


def test_failed_discovery(local):
    config, launch, stop = local
    with pytest.raises(RuntimeError, match="missing tools"), server.render_server():
        server.ensure_server(config, AsyncMock(return_value=[]))
    stop.assert_called_once_with(launch.return_value, 8123)


def test_external_and_existing(local, monkeypatch):
    config, launch, stop = local
    probe = Mock(return_value=True)
    monkeypatch.setattr(server, "_listening", probe)
    with server.render_server():
        server.ensure_server(dict(config, endpoint="https://example.org/mcp"), None)
        server.ensure_server(config, None)
    probe.assert_called_once_with("127.0.0.1", 8123)
    launch.assert_not_called()
    stop.assert_not_called()
