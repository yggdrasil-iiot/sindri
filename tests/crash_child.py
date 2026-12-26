"""Runs sindri, stops for good at the n-th time it reaches a point and says so, for a parent that then kills it.

    python -m tests.crash_child <point> <n> <sindri arguments>

The points sit around the calls that touch the disk, so the program itself has no test hook.
"""

import os
import sys
import time

from sindri import __main__, journal

point, countdown = sys.argv[1], int(sys.argv[2])


def reach(name):
    global countdown
    if name == point:
        countdown -= 1
        if countdown == 0:
            print("REACHED", file=sys.stderr, flush=True)
            time.sleep(600)


class Disk:
    def __getattr__(self, name):
        return getattr(os, name)

    def write(self, fd, data):
        reach("before-write")
        if point == "half-written":
            os.write(fd, data[:len(data) // 2])
            reach("half-written")
            os.write(fd, data[len(data) // 2:])
        else:
            os.write(fd, data)
        reach("written")
        return len(data)

    def fsync(self, fd):
        os.fsync(fd)
        reach("synced")

    def replace(self, a, b):
        reach("before-replace")
        os.replace(a, b)
        reach("replaced")


journal.os = Disk()
sys.exit(__main__.main(sys.argv[3:]))
