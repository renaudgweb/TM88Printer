#!/bin/bash

cd "$(dirname "$0")" || exit 1

txt=$(<acars.txt)

curl --location -X POST --form-string "text=$txt" 'localhost:5000'
