# climas-tree

A terminal animation: a Christmas tree that is a bouldering wall. Every process
on your machine sets a route on it, built from the threads, memory, CPU, child
processes and open files it is using. Busy processes climb, fall, dyno and top
out at the star, then come down the mountain on skis, a snowboard or a sled.

```
python3 climas-tree.py
```

```
usage: climas-tree.py [-h] [--speed SPEED] [--screensaver]
                      [--climbers CLIMBERS]

options:
  -h, --help           show this help message and exit
  --speed SPEED        climbing speed multiplier
  --screensaver        quit on any key
  --climbers CLIMBERS  how many processes climb: 'all' (default) or a number
                       (busiest first)
```

As a tmux screensaver (starts after 5 idle minutes, any key returns):

```
set -g lock-after-time 300
set -g lock-command "python3 /path/to/climas-tree.py --screensaver"
```

Python 3 standard library only. Press `q` or Ctrl-C to quit.

Started from [swan2718/rbmas-tree](https://github.com/swan2718/rbmas-tree),
a red-black tree drawn as a Christmas tree.
