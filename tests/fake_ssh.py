#!/usr/bin/env python3
"""Stand-in for ssh in tests: drops the options and the host, then runs the remote command locally with sh -c,
just as ssh hands it to the remote shell."""
import os
import sys

args = sys.argv[1:]
while args and args[0].startswith("-"):
    flag = args.pop(0)
    if flag == "-o" and args:
        args.pop(0)
host = args.pop(0)
os.execvp("sh", ["sh", "-c", " ".join(args)])
