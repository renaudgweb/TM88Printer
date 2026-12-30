# TM88Printer
Print server, Telegram bot &amp; apps for the **Epson TM-T88III** receipt printer (serial port), ported from
[CatPrinter](https://github.com/renaudgweb/CatPrinter). The printer is driven by the
[tm88](https://pypi.org/project/tm88/) library.

- `print_server.py`: serial driver + HTTP API on `localhost:5000` + raw PostScript printer on `localhost:9100`.
- `app/telegram_bot/bot.py`: Telegram bot printing messages, pictures, web pages, weather, QR codes, paper wallets...
- `app/monitor/tm88_monitor.py`: printer alerts on Telegram (paper out or low, cover open, printer error,
  print server unreachable), with reminders while the problem lasts and a message once it is solved.


## Install

Raspberry Pi OS / Debian (Bookworm or newer, Python ≥ 3.11), and a TM-T88III on a crossed (*null-modem*) serial
cable or a USB-serial adapter.

**You need API keys from: Telegram Bot, OpenWeather and OpenAI** (only the Telegram token is mandatory).

> `sudo ./install.sh`

- **[D]efault**: system packages, Python virtualenv (`.venv`), configuration (`app/config/config.ini`)
  and 3 systemd services started at boot: `tm88printer-server`, `tm88printer-bot`, `tm88printer-monitor`.
  CatPrinter uses the same ports: if it is installed on the same machine, its services can be stopped.
- **[W]eb**: Apache + PHP page showing the services logs (`http://<pi-address>/tm88log/`).
- **[S]tart** (optional): plays `Sound/start.wav` on the headphone jack at boot (`tm88printer-sound` service).
  Turn it off with `sudo systemctl disable tm88printer-sound`.

`wkhtmltopdf` (web pages printing) and `weather-util` (`/weather`) are optional. Debian 13 no longer ships
`wkhtmltopdf`: `install.sh` then installs its last upstream package (arm64 / amd64, checksum verified).

Services:

> `systemctl status tm88printer-server tm88printer-bot tm88printer-monitor`

> `journalctl -u tm88printer-bot -f`


## Configuration

`app/config/config.ini` (see `app/config/config.example.ini`, never committed). After a change:

> `sudo systemctl restart tm88printer-server tm88printer-bot tm88printer-monitor`

- `PORT`: serial port of the printer, `/dev/ttyUSB0` by default. With several USB-serial adapters, prefer the stable
  path shown by `ls /dev/serial/by-id/`.
- `BAUD`: speed set by the DIP switches of the printer, 38400 by default.
- `ALLOWED_USER_IDS`: comma separated Telegram user ids allowed to use the bot. **Empty = nobody.**
  Send any message to your bot: it answers with your id, add it to this list.
- `ALERT_CHAT_IDS`: comma separated chat ids receiving the printer alerts, users or groups
  (`/start` in a chat shows its id; add the bot to a group first). **Empty = the `ALLOWED_USER_IDS` users.**
  Every recipient must have started a conversation with the bot. Check the setup with:

  > `.venv/bin/python app/monitor/tm88_monitor.py --test`
- `OPENAI_CHAT_MODEL` / `OPENAI_IMAGE_MODEL`: models used by `/gpt` and `/dalle`.


The `config.ini` of CatPrinter also works here: add the `[Printer]` section if the defaults do not suit.


## HTTP API (localhost:5000)

Use `--form-string` for text: with `--form`, a text starting with `@` or `<` would be read from a file.

One request = one ticket, cut at the end. With `cut=0` the paper is not cut: the next request continues the ticket.

Send image:
> `curl -X POST -F image=@/home/your/path/test.png localhost:5000`

Send text (`font` is a font file of the `fonts/` folder, like `Peignot.ttf`):
> `curl -X POST --form-string 'text=Lorem ipsum.' -F font=Peignot.ttf -F size=48 localhost:5000`

Banner: `size=fit` picks the biggest size at which the longest word still fits the paper:
> `curl -X POST --form-string 'text=Joyeux anniversaire' -F font=le-murmure.ttf -F size=fit localhost:5000`

Feed paper (in dots, 180 per inch, rounded up to a line of 30), without cutting it:
> `curl -X POST -F feed=100 -F cut=0 localhost:5000`

Printer status (`address` is `null` when the printer does not answer):
> `curl localhost:5000`

Invalid values are refused with HTTP 400. Differences with CatPrinter: `cut` is new, `energy` is ignored,
a negative `feed` is refused, and a text sent with an image is printed above it.

HTML to image:
> `wkhtmltoimage --width 512 https://example.com /home/your/path/test.png`

> `wkhtmltoimage --width 512 --height 500 https://example.com /home/your/path/test.png`


## Telegram bot

Send a message, a picture or a web page URL to print it. `/help` lists the commands:
`/feed`, `/fonts`, `/font <number> [text]`, `/banner <text>`, `/qr <text>`, `/meteo <city>`, `/weather <ICAO>`, `/geo <lat> <lon>`, `/iss`, `/crypto`,
`/btc`, `/eth` (paper wallets), `/gpt <prompt>`, `/dalle <prompt>`, `/reboot`, `/shutdown`.

`/fonts` sends a numbered sheet of every font (nothing is printed). `/font <number>` sets the font of your
messages and banners, kept across restarts in `app/config/bot_data.pickle`; `/font <number> <text>` prints
once with it. `/banner <text>` prints the text as big as the paper allows.

`/reboot` and `/shutdown` need passwordless `sudo` for the user running the services.

Paper wallets are generated in memory and never written to disk. The Bitcoin private key is printed
in WIF format (importable in Electrum, Bitcoin Core, Sparrow...).


## Other tools

- `app/message/message_cli.sh`, `app/web_print/web.sh`: interactive (whiptail) message / web page printing.
- `app/stream_data/std_in.py`, `app/stream_data/serial_usb.py`: print standard input / a USB serial port line by line.
- `app/meteo+/app.sh`: print `acars.txt`.

Run Python tools with the project virtualenv: `.venv/bin/python app/stream_data/std_in.py file.txt`.


## Troubleshooting

Stop the server first, only one program can use the serial port: `sudo systemctl stop tm88printer-server`. Then:
> `.venv/bin/tm88 --etat`

- **"Pas de réponse valide"**: power, cable (crossed, *null-modem*), or `BAUD` not matching the DIP switches.
- **"Permission denied"**: the user is not in the `dialout` group (`install.sh` adds it, log in again).
- **Garbage on paper**: another program uses the same serial port, or the printer was turned off during a ticket.

**Paper out or cover open during a ticket**: the printer is given one minute, then the alert is sent. Once it is
ready again, the whole ticket is printed once more, after a cut. If it fails a second time, it is dropped.
Tickets waiting in the queue are kept, as long as the server runs.


## Tests

> `.venv/bin/python -m unittest discover tests -v`


### Credits
[CatPrinter](https://github.com/renaudgweb/CatPrinter)

[amber-sixel gb01print](https://github.com/amber-sixel/gb01print)

[xssfox print_server](https://gist.github.com/xssfox/b911e0781a763d258d21262c5fdd2dec)
