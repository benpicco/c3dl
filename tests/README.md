# Tests

```sh
tests/run                                                 # everything, in parallel
cd tests && python3 -m unittest -v test_c3dl.FTPTest      # one class
cd tests && python3 -m unittest test_c3dl.FTPTest.test_links
```

They need Python 3, `wget` and IPv6 on the loopback interface; the HTTPS test
is skipped without `openssl`. Everything happens in temporary directories with
local servers (`servers.py`). Your own queue and other machines are not touched.

SFTP is tested with a stand-in for `curl` (`fakebin/curl`), as Python comes
without an SFTP server. It imitates curl 8.20, so trying a real server is still
worthwhile after changing how `curl` is called.
