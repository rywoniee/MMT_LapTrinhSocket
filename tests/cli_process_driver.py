"""Run the real CLI with scripted input; this does not test console rendering."""
import sys
import threading
from pathlib import Path

from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.plain_text import PlainTextOutput

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from main import main


def run():
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=PlainTextOutput(sys.stdout)):
        def forward_input():
            for line in sys.stdin:
                pipe.send_text(line.rstrip("\r\n") + "\r")

        feeder = threading.Thread(target=forward_input, name="ScriptedInput", daemon=True)
        feeder.start()
        main()
        feeder.join(timeout=2)
    remaining = [thread.name for thread in threading.enumerate()
                 if thread is not threading.main_thread()]
    if remaining:
        raise RuntimeError(f"Workers still running after CLI exit: {remaining}")


if __name__ == "__main__":
    run()
