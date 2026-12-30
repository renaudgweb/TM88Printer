#!/bin/bash
#
## Install script
## Run this with sudo !
#
# Quitte le programme si une commande échoue
set -o errexit
# Quitte le programme si variable non definie
set -o nounset
# Quitte le programme si une commande échoue dans un pipe
set -o pipefail

clear
cat << "EOF"

Installation script for the TM88 printer



                         /\_/\
                        ( o.o )
                         > ^ <




EOF

# Dossier du projet (celui de ce script) et utilisateur qui fera tourner les services
current_path=$(dirname "$(readlink -f "$0")")
run_user=${SUDO_USER:-}

if [ "$(id -u)" -ne 0 ] || [ -z "$run_user" ] || [ "$run_user" = "root" ]; then
    echo "⛔️ Run this script with sudo from your normal user: sudo ./install.sh"
    exit 1
fi

config_file="$current_path/app/config/config.ini"
services="tm88printer-server tm88printer-bot tm88printer-monitor"

write_service() {  # name, description, script, units to start after
    cat > "/etc/systemd/system/$1.service" << EOF
[Unit]
Description=$2
Wants=$4
After=$4

[Service]
User=$run_user
WorkingDirectory=$current_path
Environment=PYTHONUNBUFFERED=1
ExecStart="$current_path/.venv/bin/python" "$current_path/$3"
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
}

write_config() {
    read -r -p "Printer serial port (empty = /dev/ttyUSB0): " printer_port
    read -r -p "Printer speed, as set by its DIP switches (empty = 38400): " printer_baud
    read -r -p "Telegram Bot TOKEN: " telegram_bot_token
    read -r -p "Allowed Telegram user ids (comma separated, empty = nobody): " allowed_user_ids
    read -r -p "OpenAI API KEY: " openai_api_key
    read -r -p "Printer alerts chat ids (comma separated, empty = allowed users): " alert_chat_ids
    read -r -p "OpenWeather API KEY: " openweather_api_key

    # Valeurs écrites telles quelles (pas d'interprétation des % ni des guillemets),
    # fichier lisible par son seul propriétaire dès sa création
    ( umask 077; printf '%s\n' \
        "# TM88Printer configuration (see config.example.ini)" \
        "" \
        "[Printer]" \
        "PORT = ${printer_port:-/dev/ttyUSB0}" \
        "BAUD = ${printer_baud:-38400}" \
        "" \
        "[Telegram_api]" \
        "TELEGRAM_BOT_TOKEN = $telegram_bot_token" \
        "ALLOWED_USER_IDS = $allowed_user_ids" \
        "ALERT_CHAT_IDS = $alert_chat_ids" \
        "" \
        "[OpenAI_api]" \
        "OPENAI_API_KEY = $openai_api_key" \
        "OPENAI_CHAT_MODEL = gpt-5-mini" \
        "OPENAI_IMAGE_MODEL = gpt-image-2" \
        "" \
        "[Openweather_api]" \
        "OPENWEATHER_API_KEY = $openweather_api_key" \
        > "$config_file" )
}

# wkhtmltopdf (web pages printing): Debian 13 no longer ships it and the project is archived.
# Fallback: its last upstream package, built for Debian 12 (bookworm), which also works on Debian 13.
install_wkhtmltopdf() {
    local version=0.12.6.1-3 arch sha deb
    if command -v wkhtmltoimage > /dev/null; then
        echo "wkhtmltopdf is already installed ✔️"
        return
    fi
    if apt-cache show wkhtmltopdf > /dev/null 2>&1 && apt-get install -y wkhtmltopdf; then
        return
    fi
    arch=$(dpkg --print-architecture)
    case $arch in
        arm64) sha=b6606157b27c13e044d0abbe670301f88de4e1782afca4f9c06a5817f3e03a9c;;
        amd64) sha=98ba0d157b50d36f23bd0dedf4c0aa28c7b0c50fcdcdc54aa5b6bbba81a3941d;;
        *) echo "⚠️ No wkhtmltopdf package for $arch: web pages printing won't work"; return;;
    esac
    deb=$(mktemp --suffix=.deb)
    chmod 644 "$deb"  # readable by apt's _apt user
    if curl -fsSL -o "$deb" "https://github.com/wkhtmltopdf/packaging/releases/download/$version/wkhtmltox_${version}.bookworm_$arch.deb" \
        && echo "$sha  $deb" | sha256sum --check --quiet - \
        && apt-get install -y "$deb"; then
        echo "wkhtmltopdf $version is installed successfully ✔️"
    else
        echo "⚠️ wkhtmltopdf could not be installed: web pages printing won't work"
    fi
    rm -f "$deb"
}

# CatPrinter uses the same ports (5000, 9100), and a Telegram token only serves one bot at a time.
stop_catprinter() {
    if ! systemctl cat catprinter-server > /dev/null 2>&1; then
        return
    fi
    read -r -p "CatPrinter is installed here and uses the same ports: stop and disable its services? [Y/n] " stop
    case $stop in
        [Nn]* ) echo "⚠️ CatPrinter kept: tm88printer-server won't start while it is running";;
        * ) for service in server bot monitor sound; do
                systemctl disable --now "catprinter-$service" 2> /dev/null || true
            done
            echo "CatPrinter services are stopped ✔️";;
    esac
}

default_install() {
    echo "Default Install..."

    apt-get update
    apt-get install -y python3 python3-venv alsa-utils curl ghostscript libopenjp2-7
    # Optionnels : absents de certaines versions de Debian
    apt-get install -y weather-util || echo "⚠️ weather-util is not available: /weather won't work"
    install_wkhtmltopdf
    echo "APT packages are installed successfully ✔️"

    sudo -u "$run_user" python3 -m venv "$current_path/.venv"
    sudo -u "$run_user" "$current_path/.venv/bin/pip" install --upgrade -r "$current_path/requirements.txt"
    echo "Pip packages are installed successfully ✔️"

    if [ -f "$config_file" ]; then
        read -r -p "$config_file already exists, keep it? [Y/n] " keep
        case $keep in
            [Nn]* ) write_config;;
            * ) echo "Config kept: compare it with app/config/config.example.ini for new settings.";;
        esac
    else
        write_config
    fi
    chown "$run_user": "$config_file"
    chmod 600 "$config_file"
    echo "Config file is written successfully ✔️"

    # Accès au port série (pris en compte au démarrage des services)
    usermod -aG dialout "$run_user"
    stop_catprinter

    write_service tm88printer-server "TM88 printer driver and HTTP API" print_server.py network.target
    write_service tm88printer-bot "TM88 printer Telegram bot" app/telegram_bot/bot.py "network-online.target tm88printer-server.service"
    write_service tm88printer-monitor "TM88 printer status monitor" app/monitor/tm88_monitor.py tm88printer-server.service
    systemctl daemon-reload
    # shellcheck disable=SC2086
    systemctl enable $services
    # shellcheck disable=SC2086
    systemctl restart $services
    echo "Services are installed successfully ✔️ (logs: journalctl -u tm88printer-bot -f)"

    while true
    do
        echo "Default install is done ✔️"
        echo "Now, make your choice: [R]eboot🔄, [S]tart▶️, [W]eb🌐 or [Q]uit🚪 : "
        read -r REPLY
        case $REPLY in
            [Rr]* ) reboot; break;;
            [Ss]* ) start_install; break;;
            [Ww]* ) web_install; break;;
            [Qq]* ) echo "Bye 👋"; exit;;
            * ) echo "⛔️Enter one of these letters: R, S, W or Q";;
        esac
    done
}

start_install() {
    echo "Start Install..."

    # Réessaie quelques secondes si la carte son n'est pas encore prête, puis abandonne
    cat > /etc/systemd/system/tm88printer-sound.service << EOF
[Unit]
Description=TM88 printer startup sound

[Service]
User=$run_user
ExecStart=/usr/bin/aplay -D plughw:Headphones -q "$current_path/Sound/start.wav"
Restart=on-failure
RestartSec=1

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable --now tm88printer-sound
    echo "Startup sound is installed successfully ✔️ (you should hear it now)"

    while true
    do
        echo "Start install is done ✔️"
        echo "Now, make your choice: [R]eboot🔄, [D]efault⚙️, [W]eb🌐 or [Q]uit🚪 : "
        read -r REPLY
        case $REPLY in
            [Rr]* ) reboot; break;;
            [Dd]* ) default_install; break;;
            [Ww]* ) web_install; break;;
            [Qq]* ) echo "Bye 👋"; exit;;
            * ) echo "⛔️Enter one of these letters: R, D, W or Q";;
        esac
    done
}

web_install() {
    echo "Web Install..."

    apt-get update
    apt-get install -y php apache2
    echo "Apache2 and PHP installed successfully ✔️"

    # Lecture des logs des services par le serveur web
    usermod -aG systemd-journal www-data
    mkdir -p /var/www/html/tm88log
    cat > /var/www/html/tm88log/index.php << 'EOF'
<?php
$log = shell_exec('journalctl -u tm88printer-server -u tm88printer-bot -u tm88printer-monitor -n 300 --no-pager 2>&1');
?><!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <script src="https://cdn.tailwindcss.com"></script>
    <title>TM88 Printer Logs</title>
</head>
<body style="background-color:lightgrey;">
    <h1 class="text-center text-3xl font-bold underline font-mono">TM88 Printer Logs</h1>
    <div style="margin:2%;">
        <pre style="white-space:pre-wrap;"><code class="font-mono" style="font-size:12px;background:greenyellow;word-wrap:break-word;"><?= htmlspecialchars((string) $log) ?></code></pre>
    </div>
</body>
</html>
EOF
    systemctl restart apache2
    echo "PHP file generated successfully ✔️"
    ip_priv=$(hostname -I | awk '{print $1}')
    printf "\nYour logs can be readable at : http://%s/tm88log/ \n\n" "$ip_priv"

    while true
    do
        echo "Web install is done ✔️"
        echo "Now, make your choice: [R]eboot🔄, [D]efault⚙️, [S]tart▶️ or [Q]uit🚪 : "
        read -r REPLY
        case $REPLY in
            [Rr]* ) reboot; break;;
            [Dd]* ) default_install; break;;
            [Ss]* ) start_install; break;;
            [Qq]* ) echo "Bye 👋"; exit;;
            * ) echo "⛔️Enter one of these letters: R, D, S or Q";;
        esac
    done
}

while true
do
    echo "Choose your install : [D]efault⚙️, [S]tart▶️, [W]eb🌐 or [Q]uit🚪 : "
    read -r REPLY
    case $REPLY in
        [Dd]* ) default_install; break;;
        [Ss]* ) start_install; break;;
        [Ww]* ) web_install; break;;
        [Qq]* ) echo "Bye 👋"; exit;;
        * ) echo "⛔️Enter one of these letters: D, S, W or Q";;
    esac
done
