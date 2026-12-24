"""An error that ends the worker of a turn leaves a line in the log, without what was said."""
import sys
from concurrent.futures import Future
from unittest.mock import Mock, patch

from tests.ai_robot_paths import load_module


def test_a_lost_turn_is_logged_without_its_text():
    with patch.dict(sys.modules, {name: Mock() for name in (  # They need a configuration file.
            "core.utils.util", "core.utils.output_counter", "core.handle.abortHandle", "core.handle.intentHandler", "core.handle.sendAudioHandle")}):
        receive = load_module("receiveAudioHandle", "lost_receive")
    conn, turn = Mock(), Future()

    def chat():
        raise ValueError("Panni titka")

    try:
        chat()
    except ValueError as exc:
        turn.set_exception(exc)
    receive._log_lost(conn, turn)
    line, = (call.args[0] for call in conn.logger.bind.return_value.error.call_args_list)
    assert "ValueError in chat, test_turn_lost.py:" in line and "Panni" not in line
    done, cancelled = Future(), Future()
    done.set_result(True)
    cancelled.cancel()
    receive._log_lost(conn, done)
    receive._log_lost(conn, cancelled)
    assert conn.logger.bind.return_value.error.call_count == 1
