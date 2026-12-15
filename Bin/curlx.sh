#!/usr/bin/env bash

set -x

# usage: curlx <url> <file name>
curl -fS --retry 3 --retry-delay 2 -C - --progress-bar -L "$1" -o "$2"
