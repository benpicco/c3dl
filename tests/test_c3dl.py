#!/usr/bin/env python3
"""Regression tests for c3dl. See README.md for how to run them."""
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

HERE = Path(__file__).resolve().parent
C3DL = HERE.parent / "c3dl"
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))

from servers import FTPServer, HTTPServer  # noqa: E402

loader = SourceFileLoader("c3dl", str(C3DL))
c3dl = module_from_spec(spec_from_loader("c3dl", loader))
loader.exec_module(c3dl)

DATA = bytes(i * 7 % 251 for i in range(1_000_000))
MOVIE = "Sirāt (2025) 1080p HEVC [deu,spa] BLURAY.mkv"


class TestCase(unittest.TestCase):
    """Every test gets its own directory, queue and servers."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="c3dl-test-"))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.root = self.tmp / "root"  # what the servers offer
        self.out = self.tmp / "out"    # where downloads go
        self.root.mkdir()
        (self.tmp / "wgetrc").touch()  # ignore the user's own settings
        self.env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        self.env.update(C3DL_STATE_DIR=str(self.tmp / "state"), WGETRC=str(self.tmp / "wgetrc"),
                        PATH=f"{HERE / 'fakebin'}:{os.environ['PATH']}",
                        FAKE_SFTP_ROOT=str(self.root), FAKE_SFTP_CUTS=str(self.tmp / "cuts"))

    def serve(self, server_class, *args):
        server = server_class(self.root, *args)
        self.addCleanup(server.close)
        return server

    def file(self, path, data=DATA):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def folder_tree(self):
        """A folder /media/Filme with neighbours that must not be downloaded."""
        self.file("media/parent.txt", b"parent")
        self.file("media/Other/other.txt", b"other")
        self.file(f"media/Filme/{MOVIE}")
        self.file("media/Filme/50% off #1; what?.txt", b"1")
        self.file("media/Filme/a%20b & <c>.txt", b"2")
        self.file("media/Filme/nothing", b"")
        self.file("media/Filme/Sub [x]/s.txt", b"3")
        self.file("media/Filme/Sub [x]/deep/d.txt", b"4")
        for i in range(8):  # listed at the same time
            self.file(f"media/Filme/s{i}/n{i}.txt", str(i).encode())
        (self.root / "media/Filme/empty").mkdir()

    def c3dl(self, *args, code=0, stdin=None):
        p = subprocess.run([C3DL, *map(str, args)], env=self.env, cwd=self.tmp, text=True,
                           input=stdin, capture_output=True, timeout=60)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        return p.stdout + p.stderr

    def add(self, *urls):
        return self.c3dl("add", "-d", self.out, *urls)

    def run_once(self, *args, code=0):
        return self.c3dl("run", "--once", *args, code=code)

    def start_runner(self, *args):
        p = subprocess.Popen([C3DL, "run", *args], env=self.env, cwd=self.tmp,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             # ignored if the tests run as a background job
                             preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))

        def stop():
            if p.poll() is None:
                p.terminate()
            p.wait(timeout=20)
        self.addCleanup(stop)
        return p

    def status(self):
        return json.loads(self.c3dl("status", "--json"))

    def wait_for(self, condition, what):
        end = time.time() + 20
        while time.time() < end:
            if condition():
                return
            time.sleep(0.05)
        self.fail(f"timeout waiting for {what}\n{self.c3dl('status', '--all')}")

    def wait_counts(self, **counts):
        self.wait_for(lambda: counts.items() <= self.status()["counts"].items(), counts)

    def part_size(self):
        return sum(p.stat().st_size for p in self.out.rglob("*.part"))

    def assertDownloaded(self, name, data=DATA):
        self.assertTrue((self.out / name).read_bytes() == data, f"{name} differs")

    def assertSameTree(self, a, b):
        def tree(top):
            return {str(p.relative_to(top)): p.is_dir() or p.read_bytes()
                    for p in Path(top).rglob("*")}
        a, b = tree(a), tree(b)
        self.assertEqual(sorted(a), sorted(b))
        self.assertTrue(a == b, "file contents differ")


class QueueTest(TestCase):
    def test_download_and_status(self):
        self.file("a.bin")
        http = self.serve(HTTPServer)
        self.add(f"{http.url}/a.bin", f"{http.url}/missing")
        self.assertEqual(self.status()["counts"],
                         {"active": 0, "queued": 2, "done": 0, "failed": 0})
        self.run_once(code=1)
        status = self.status()
        self.assertFalse(status["running"])
        done, failed = status["downloads"]
        self.assertEqual((done["state"], done["bytes"]), ("done", len(DATA)))
        self.assertIn("404", failed["error"])
        self.assertDownloaded("a.bin")
        self.assertEqual(os.listdir(self.out), ["a.bin"])
        self.assertIn("404", self.c3dl("status"))

    def test_add_input(self):
        out = self.c3dl("add", "-d", self.out, "-f", "-", stdin=(
            "# comment\n\nhttp://host/a\nhttp://host/a\nhttp://host/x/a\n"))
        self.assertIn("already queued", out)
        self.assertIn("added 2", out)
        self.assertEqual([Path(d["dest"]).name for d in self.status()["downloads"]],
                         ["a", "a.1"])
        self.assertIn("invalid URL", self.c3dl("add", "--", "--evil", "file:///x", code=1))
        self.c3dl("add", code=1)

    def test_existing_file_is_kept(self):
        self.file("a.bin")
        http = self.serve(HTTPServer)
        self.out.mkdir()
        (self.out / "a.bin").write_bytes(b"mine")
        self.add(f"{http.url}/a.bin")
        self.run_once()
        self.assertDownloaded("a.bin", b"mine")
        self.assertDownloaded("a.1.bin")

    def check_parallel(self, args, expected):
        http = self.serve(HTTPServer)
        http.delay = 0.08
        for i in range(12):
            self.file(f"f{i}")
        self.add(*(f"{http.url}/f{i}" for i in range(12)))
        self.run_once(*args)
        self.assertEqual(http.peak, expected)
        self.assertEqual(self.status()["counts"]["done"], 12)

    def test_parallel_default(self):
        self.check_parallel([], 10)

    def test_parallel_option(self):
        self.check_parallel(["-n", "4"], 4)
        self.c3dl("run", "-n", "0", code=2)

    def test_run_waits_for_new_downloads(self):
        self.file("a.bin")
        http = self.serve(HTTPServer)
        runner = self.start_runner()
        self.wait_for(lambda: self.status()["running"], "runner")
        self.add(f"{http.url}/a.bin")
        self.wait_counts(done=1)
        self.add(f"{http.url}/missing")
        self.wait_counts(failed=1)
        self.assertIsNone(runner.poll())
        self.assertIn("already running", self.run_once(code=1))

    def test_progress(self):
        self.file("a.bin")
        http = self.serve(HTTPServer)
        http.delay = 0.3
        self.add(f"{http.url}/a.bin")
        self.start_runner()
        self.wait_for(lambda: self.status()["downloads"][0]["bytes"], "progress")
        d = self.status()["downloads"][0]
        self.assertEqual((d["state"], d["total"]), ("active", len(DATA)))
        self.assertGreater(d["speed"], 0)
        self.assertIn("%", self.c3dl("status"))

    def test_clear(self):
        self.file("a.bin")
        http = self.serve(HTTPServer)
        self.add(f"{http.url}/a.bin", f"{http.url}/missing")
        self.run_once(code=1)
        self.c3dl("clear")
        self.assertEqual([d["state"] for d in self.status()["downloads"]], ["failed"])
        self.c3dl("clear", "--failed")
        self.assertEqual(self.status()["downloads"], [])
        self.assertDownloaded("a.bin")

    def test_clear_all_cancels(self):
        self.file("a.bin")
        http = self.serve(HTTPServer)
        http.delay = 0.5
        self.add(f"{http.url}/a.bin", f"{http.url}/a.bin?2")
        runner = self.start_runner("-n", "1")
        self.wait_for(self.part_size, "partial file")
        self.c3dl("clear", "--all")
        self.wait_for(lambda: not os.listdir(self.out), "removal of the partial file")
        self.assertEqual(self.status()["downloads"], [])
        self.assertIsNone(runner.poll())

    def test_old_queue_is_upgraded(self):
        self.file("a.bin")
        http = self.serve(HTTPServer)
        (self.tmp / "state").mkdir()
        db = sqlite3.connect(self.tmp / "state/queue.db")
        db.execute("""CREATE TABLE downloads (
            id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL, dest TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'queued', size INTEGER,
            start_size INTEGER NOT NULL DEFAULT 0, started REAL, finished REAL, error TEXT)""")
        db.execute("INSERT INTO downloads (url, dest) VALUES (?, ?)",
                   (f"{http.url}/a.bin", str(self.out / "a.bin")))
        db.commit()
        db.close()
        self.run_once()
        self.assertDownloaded("a.bin")


class ResumeTest(TestCase):
    def interrupt(self, sig):
        """Stop the runner in the middle of a download."""
        self.file("a.bin")
        http = self.serve(HTTPServer)
        http.delay = 0.2
        self.add(f"{http.url}/a.bin")
        runner = self.start_runner()
        self.wait_for(lambda: self.part_size() >= 200000, "partial file")
        runner.send_signal(sig)
        runner.wait(timeout=20)
        return http

    def test_interrupted(self):
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(sig):
                http = self.interrupt(sig)
                self.assertEqual(self.status()["counts"]["queued"], 1)
                http.delay = 0
                self.run_once()
                self.assertDownloaded("a.bin")
                self.assertGreaterEqual(http.requests[-1][1], 200000)
                self.c3dl("clear")
                (self.out / "a.bin").unlink()

    def test_runner_killed(self):
        http = self.interrupt(signal.SIGKILL)
        # wget is still alive and must not get a rival writing to its file
        self.assertIn("already running", self.run_once(code=1))
        http.delay = 0
        self.wait_for(lambda: not self.status()["running"], "wget to finish")
        self.run_once()
        self.assertDownloaded("a.bin")

    def test_server_without_resume(self):
        http = self.interrupt(signal.SIGTERM)
        http.delay, http.ranges = 0, False
        self.run_once()
        self.assertDownloaded("a.bin")

    def test_retry_continues_partial_file(self):
        self.file("a.bin")
        http = self.serve(HTTPServer)
        http.cut_at = 600000
        self.add(f"{http.url}/a.bin")
        self.run_once(code=1)
        self.assertEqual(self.part_size(), 600000)
        http.cut_at = None
        self.assertIn("requeued 1", self.c3dl("retry"))
        self.run_once()
        self.assertDownloaded("a.bin")
        self.assertEqual(http.requests[-1], ("/a.bin", 600000))


class HTTPFolderTest(TestCase):
    def setUp(self):
        super().setUp()
        self.folder_tree()

    def test_folder(self):
        http = self.serve(HTTPServer)
        for url in ("/media/Filme/", "/media/Filme"):
            with self.subTest(url):
                self.add(http.url + url)
                self.run_once()
                self.assertSameTree(self.root / "media/Filme", self.out / "Filme")
                self.assertEqual(os.listdir(self.out), ["Filme"])
                shutil.rmtree(self.out)

    def test_add_again_gets_only_new_files(self):
        http = self.serve(HTTPServer)
        self.add(f"{http.url}/media/Filme/")
        self.run_once()
        http.requests.clear()
        self.file("media/Filme/s1/new.txt", b"new")
        self.add(f"{http.url}/media/Filme/")
        self.run_once()
        self.assertEqual(http.requests, [("/media/Filme/s1/new.txt", 0)])
        self.assertSameTree(self.root / "media/Filme", self.out / "Filme")

    def test_ordinary_page_is_not_crawled(self):
        self.file("page/index.html", b'<title>Hi</title><a href="x.html">x</a><a href="/">home</a>')
        self.file("page/x.html", b"x")
        http = self.serve(HTTPServer)
        self.add(f"{http.url}/page/")
        self.run_once()
        self.assertEqual([str(p.relative_to(self.out)) for p in self.out.rglob("*")
                          if p.is_file()], ["page/index.html"])

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl")
    def test_certificate_errors_are_ignored(self):
        cert = self.tmp / "cert.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=wrong.example", "-keyout", cert, "-out", self.tmp / "crt"],
                       check=True, capture_output=True)
        with cert.open("ab") as f:
            f.write((self.tmp / "crt").read_bytes())
        https = self.serve(HTTPServer, cert)
        self.add(f"{https.url}/media/Filme/")
        self.run_once()
        self.assertSameTree(self.root / "media/Filme", self.out / "Filme")


class FTPTest(TestCase):
    def setUp(self):
        super().setUp()
        self.folder_tree()
        self.ftp = self.serve(FTPServer)

    def test_file_with_brackets(self):
        # "[deu,spa]" once acted as a wildcard, giving an empty file
        self.add(f"{self.ftp.url}/media/Filme/{MOVIE}", f"{self.ftp.url}/nope [x].mkv")
        self.run_once(code=1)
        self.assertDownloaded(MOVIE)
        self.assertEqual(os.listdir(self.out), [MOVIE])

    def test_folder(self):
        for url in ("/media/Filme/", "/media/Filme"):
            with self.subTest(url):
                self.add(self.ftp.url + url)
                self.run_once()
                self.assertSameTree(self.root / "media/Filme", self.out / "Filme")
                self.assertEqual(os.listdir(self.out), ["Filme"])
                shutil.rmtree(self.out)

    def test_links(self):
        folder = self.root / "media/Filme"
        (folder / "link.txt").symlink_to("../Other/other.txt")
        (folder / "loop").symlink_to("..")
        self.add(f"{self.ftp.url}/media/Filme/")
        self.run_once(code=1)
        self.assertDownloaded("Filme/link.txt", b"other")
        self.assertEqual([d["url"] for d in self.status()["downloads"] if d["state"] == "failed"],
                         [f"{self.ftp.url}/media/Filme/loop"])


class SFTPTest(TestCase):
    """These use fakebin/curl, as Python comes without an SFTP server."""
    URL = "sftp://user:secret@host"

    def test_folder(self):
        self.folder_tree()
        for url in ("/media/Filme/", "/media/Filme"):
            with self.subTest(url):
                self.add(self.URL + url)
                self.run_once()
                self.assertSameTree(self.root / "media/Filme", self.out / "Filme")
                self.assertEqual(os.listdir(self.out), ["Filme"])
                shutil.rmtree(self.out)

    def test_url_without_path(self):
        self.file("a", b"a")
        self.file("b/c", b"c")
        self.add(self.URL)
        self.run_once()
        self.assertSameTree(self.root, self.out / "host")

    def test_cut_connection_is_resumed(self):
        self.file("a.bin")
        (self.tmp / "cuts").write_text("2")
        self.add(f"{self.URL}/a.bin")
        self.run_once()
        self.assertDownloaded("a.bin")

    def test_retry_continues_partial_file(self):
        self.file("a.bin")
        (self.tmp / "cuts").write_text("3")
        self.add(f"{self.URL}/a.bin")
        self.run_once(code=1)
        self.assertEqual(self.part_size(), 300000)
        self.c3dl("retry")
        self.run_once()
        self.assertDownloaded("a.bin")

    def test_partial_file_already_complete(self):
        self.file("a.bin")
        self.add(f"{self.URL}/a.bin")
        self.out.mkdir()
        (self.out / "a.bin.c3dl-1.part").write_bytes(DATA)
        self.run_once()
        self.assertDownloaded("a.bin")
        self.assertEqual(os.listdir(self.out), ["a.bin"])

    def test_errors(self):
        self.add(f"{self.URL}/nope", "sftp://user:wrong@host/x", f"{self.URL}/nodir/")
        self.run_once(code=1)
        errors = [d["error"] for d in self.status()["downloads"]]
        self.assertIn("No such file", errors[0])
        self.assertIn("Authentication failure", errors[1])
        self.assertIn("No such file", errors[2])


class ListingTest(unittest.TestCase):
    """Listing pages as sent by servers other than Python's."""
    BASE = "http://[2001:db8::1]:3923/My%20Files/"

    def names(self, html, base=BASE):
        urls = c3dl.parse_listing(html, base)
        if urls is None:
            return None
        self.assertTrue(all(u.startswith(base) for u in urls), urls)
        return [u[len(base):] for u in urls]

    def test_apache_with_theme(self):
        self.assertEqual(self.names("""<title>[2001:db8::1]</title><a href="/">host</a>
            <a href="?C=N;O=D">Name</a><a href="?C=M;O=A">Last modified</a>
            <a href="/My%20Files/../">up</a>
            <a href="./11:14%20(2003)%20%5beng%5d.mkv">11:14</a><a href="Sub/">Sub/</a>
            <a href="https://github.com/x/y">theme</a>"""),
            ["11:14%20(2003)%20%5beng%5d.mkv", "Sub/"])

    def test_apache_without_sort_links(self):
        self.assertEqual(self.names("""<title>x</title><a href="/">Parent Directory</a>
            <a href="a&amp;b.txt">a&amp;b.txt</a>"""), ["a&b.txt"])

    def test_nginx(self):
        self.assertEqual(self.names("""<title>Index of /My Files/</title><h1>Index of</h1>
            <a href="../">../</a><a href="a.txt">a.txt</a>"""), ["a.txt"])

    def test_copyparty(self):
        self.assertEqual(self.names("""<title>host My Files</title>
            <link rel="stylesheet" href="/.cpr/w/ui.css?_=x"><a href="#" id="entree">x</a>
            <a href="?b=u">basic browser</a><a href="/">/</a><a href="/My%20Files/">My Files</a>
            <table id="files"><tr><td><a href="Season%2001/?zip=crc">zip</a></td>
            <td><a href="Season%2001/">Season 01/</a></td></tr>
            <tr><td>-</td><td><a href="a.srt">a.srt</a></td></tr></table><a href="/?h">x</a>"""),
            ["Season%2001/", "a.srt"])

    def test_ordinary_page(self):
        self.assertIsNone(self.names('<title>Blog</title><a href="post/">Post</a>'))

    def test_nothing_outside_the_folder(self):
        self.assertEqual(self.names("""<title>Index of</title><a href="%2e%2e/">x</a>
            <a href="/etc/passwd">x</a><a href="//evil/My%20Files/a">x</a><a href="sub/deep">x</a>
            <a href=".">x</a><a href="ok">ok</a>"""), ["ok"])

    def test_sftp(self):
        base = "sftp://user:secret@host/"
        self.assertEqual(c3dl.parse_sftp_listing(
            "drwxr-xr-x    7 root     root            7 Dec 27  2024 ..\n"
            "drwxr-xr-x    5 1001     994             5 Dec 28 02:56 Incoming - HERE\n"
            "-rw-r--r--    1 1001     994    3790438 Dec 23 23:19 50% #1?.pdf\n"
            "lrwxrwxrwx    1 1001     994          4 Dec 23 23:19 link -> ../x\n", base),
            {base + "Incoming - HERE/": None, base + "50%25 %231%3F.pdf": 3790438,
             base + "link": None})
        with self.assertRaises(OSError):
            c3dl.parse_sftp_listing("garbage\n", base)

    def test_local_names(self):
        for url, name in (("http://h/a%2Fb", "a_b"), ("http://h/%2e%2e", "index.html"),
                          ("http://h", "index.html"), ("http://h/a%20b?x=1", "a b"),
                          ("http://h/x/dir/", "dir"), ("http://h/", "h")):
            self.assertEqual(c3dl.url_filename(url), name, url)


if __name__ == "__main__":
    unittest.main()
