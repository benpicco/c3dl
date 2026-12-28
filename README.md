# c3dl

Downloads files from a queue, several in parallel, using `wget`.
Needs Python 3 and `wget`, plus `curl` for SFTP; Linux/Unix only.

```sh
./c3dl add https://example.com/a.iso https://example.com/b.iso
./c3dl add -d ~/Downloads -f urls.txt   # one URL per line, '-' for stdin
./c3dl add ftp://example.com/pub/music/  # everything in that folder
./c3dl add "sftp://user:password@example.com/pub/"
./c3dl run                              # 10 parallel downloads, waits for new URLs
./c3dl run -n 4 --once                  # 4 parallel, exit when the queue is empty
./c3dl status                           # from any other terminal
./c3dl status --all                     # include queued and finished
./c3dl status --json
./c3dl retry                            # requeue failed downloads
./c3dl clear                            # forget finished entries, keep files
./c3dl clear --all                      # cancel all downloads and empty the queue
```

`run` keeps going until stopped with Ctrl-C; URLs can be added at any time. Interrupted downloads stay queued and
resume on the next `run`. Existing files are never overwritten; a number is
added to the name instead.

Adding a folder downloads its files and subfolders into a folder of the same
name (`music/` above), without any parent folders. Files that already exist
there are skipped. This works for FTP, SFTP and for HTTP servers that show a directory
listing. An ordinary web page is saved as `index.html` in that folder instead.
Links to other folders on an FTP or SFTP server are not followed; they show up as failed.

TLS certificate errors (self-signed, expired, wrong host name) are ignored, so
HTTPS does not protect against someone tampering with the connection. The same
goes for SFTP host keys. Passwords in URLs are stored in the queue and shown by
`status`.

The queue and wget logs live in `~/.local/state/c3dl` (change with
`--state-dir` or `C3DL_STATE_DIR`).

Run the regression tests with `tests/run`, see [tests/README.md](tests/README.md).
