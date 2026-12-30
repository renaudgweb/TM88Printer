#!/usr/bin/env python3

## Read from standard input (stdin) :
# cat file.txt | python3 std_in.py
# echo "Hello World" | python3 std_in.py

## Read an input file :
# python3 std_in.py file.txt

## Interactive mode (keyboard input) :
# python3 std_in.py
## The script waits for you to type a line on the keyboard, then it will
## send it as a POST after Enter. If you want to quit, use Ctrl+C (or Ctrl+D).

import fileinput
from time import sleep

import requests

try:
    for line in fileinput.input():
        sleep(0.5)
        print(line)
        requests.post('http://localhost:5000', data={'text': line, 'size': '18', 'cut': '0'}, timeout=60)
except KeyboardInterrupt:
    print(" -> Interrupted")
requests.post('http://localhost:5000', timeout=60)  # nothing more to print: cut the ticket
