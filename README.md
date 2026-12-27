# c3dl

Downloads files from a queue, several in parallel, using `wget`.
Needs Python 3 and `wget`; Linux/Unix only.

```sh
./c3dl add https://example.com/a.iso https://example.com/b.iso
./c3dl add -d ~/Downloads -f urls.txt   # one URL per line, '-' for stdin
./c3dl run                              # 10 parallel downloads, waits for new URLs
./c3dl run -n 4 --once                  # 4 parallel, exit when the queue is empty
./c3dl status                           # from any other terminal
./c3dl status --all                     # include queued and finished
./c3dl status --json
./c3dl retry                            # requeue failed downloads
./c3dl clear                            # forget finished entries, keep files
```

`run` keeps going until stopped with Ctrl-C; URLs can be added at any time. Interrupted downloads stay queued and
resume on the next `run`. Existing files are never overwritten; a number is
added to the name instead.

The queue and wget logs live in `~/.local/state/c3dl` (change with
`--state-dir` or `C3DL_STATE_DIR`).
