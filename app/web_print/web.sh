#!/bin/bash

cd "$(dirname "$0")" || exit 1

URL=$(whiptail --title "TM88 Printer Web Print" --inputbox "Bonjour et bienvenue, veuillez entrer une URL: " 10 60 3>&1 1>&2 2>&3) || { echo "Message annulé."; exit 0; }

case "$URL" in
    http://*|https://*) ;;
    *) echo "URL invalide (http:// ou https:// attendu)."; exit 1;;
esac

rm -f test.png
# wkhtmltoimage often exits with 1 on minor load errors while still rendering the page
wkhtmltoimage --quiet --width 512 --disable-local-file-access "$URL" test.png

if [ -s test.png ]; then
    curl --location -X POST --form "image=@test.png" 'localhost:5000'
else
    echo "Impossible d'afficher la page."
    exit 1
fi
