# MMT_LapTrinhSocket

## Structure


## How to run
Install the runtime dependency (Python 3.9 or newer):

```bash
python -m pip install -r requirements.txt
```

Run the web-app (web is the default UI):

```bash
python main.py --name user_name --port 5001 --web-port 8001
```

Explicit web mode:

```bash
python main.py --name Quan --port 5001 --ui web
```

Terminal mode starts TCP chat and UDP discovery without an HTTP server or browser:

```bash
python main.py --name Quan --port 5001 --ui cli
python main.py --name Quan --port 5001 --ui cli --bcast 127.255.255.255
```

The terminal shows configured ports and peer/message events. Its commands are
`/help`, `/list`, `/chat <name|number>`, `/send <file_path>`, `/leave`, `/status online`, `/status away`,
and `/quit`; Ctrl+C or EOF also
shuts down services and exits. `/list` shows numbered available peers (including
away peers) with names, IP addresses, and statuses. Numbers keep their peer IDs
until the next `/list`. `/chat` matches exact names, including spaces, and rejects
ambiguous names; use `/list` and select by number to distinguish them. All-decimal
arguments always mean numbers from the most recent `/list`, so select numeric
usernames using their displayed list number. Run `/list` before selecting by
number. Discovery changes never renumber that saved list; an offline entry is
rejected rather than replaced with another peer.

Type normal text to send to the selected peer. Leading and trailing whitespace
is stripped by the existing message API; internal whitespace is preserved.
Unknown slash commands are errors. `/leave` sends BYE and closes only the selected
peer's TCP connection, clears the selection, and keeps history and discovery
running. Select a peer again with `/chat` to reconnect. `/leave`,
`/list` and `/help` take no arguments; `/status` accepts
exactly one of `online` or `away`. Peer arrivals, departures, and status changes
produce notifications; unchanged periodic announcements stay quiet. Blank input
is ignored. `/send` sends a regular file to the selected peer in the background.
The entire argument is one path, relative to the working directory or absolute;
spaces, Windows backslashes, and matching surrounding single or double quotes
are supported. For example: `/send "D:\Course Files\slides.pdf"`.
Switching chats does not change an existing transfer's destination. CLI source
files are kept; only temporary web uploads opt into cleanup. Progress is shown
at percentage milestones for each file and peer. Sending completes when the
final packet is sent to the socket; the protocol has no receiver acknowledgement.
The web interface retains its existing features. Background output
uses `prompt_toolkit.patch_stdout()` to preserve partially typed input.
Web mode can run without installing the terminal-only dependency.

You can change the port and the web-port to suit to your needs:
- port: the port that listening TCP
- web-port: web interface portal

UDP discovery sends one presence announcement every 3 seconds to
`255.255.255.255:9999` by default. Refreshing peers or changing status sends an
immediate announcement to the same destination. Use `--udp-port` to change the
shared discovery port and `--bcast` to choose a single IPv4 destination.

LAN mode (default destination):

```bash
python main.py --name Quan --port 5001
```

Single-computer testing (use different TCP and web ports for each instance):

```bash
python main.py --name Quan --port 5001 --web-port 8001 --bcast 127.255.255.255
python main.py --name Minh --port 5002 --web-port 8002 --bcast 127.255.255.255
```

Subnet broadcast override:

```bash
python main.py --name Quan --port 5001 --bcast 192.168.1.255
```

`--bcast` must be a syntactically valid IPv4 address. Choose the broadcast address
for your subnet mask; it does not have to end in `.255`. Loopback broadcast
delivery depends on the operating system and socket configuration and may not
reach other local instances. No additional destinations are tried automatically.

Socket failures are reported on stderr with the operation, address, and OS error.
Repeated identical send failures are reported once until a send succeeds; later
announcements continue to retry the configured destination.

Run the automated tests (no LAN peers required; lifecycle tests use loopback sockets):

```bash
python -m unittest discover -s tests -v
```
