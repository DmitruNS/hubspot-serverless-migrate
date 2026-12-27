import json
import os
import shutil
import socket
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.request

import hs_migrate as hm

HERE = os.path.dirname(os.path.abspath(__file__))
BACKUP = os.path.join(HERE, "example", "dm-backup")


class MigrateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.project = os.path.join(self.tmp, "proj")
        os.makedirs(self.project)
        with open(os.path.join(self.project, "hsproject.json"), "w") as fh:
            json.dump({"name": "p", "srcDir": "src", "platformVersion": "2026.09"}, fh)
        self.report = hm.migrate(BACKUP, self.project)
        self.funcs = os.path.join(self.project, "src", "app", "functions")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def meta(self, name):
        with open(os.path.join(self.funcs, f"{name}-hsmeta.json")) as fh:
            return json.load(fh)

    def test_hsmeta_per_endpoint(self):
        m = self.meta("events-update")
        self.assertEqual(m["type"], "app-function")
        self.assertEqual(m["config"]["entrypoint"], "/app/functions/events-update.js")
        self.assertEqual(m["config"]["endpoint"], {"path": "events/update", "methods": ["POST"]})
        self.assertEqual(m["config"]["secretKeys"], ["API_BASE", "EXAMPLE_API_KEY"])
        self.assertEqual(self.meta("quote")["config"]["endpoint"]["methods"], ["GET", "POST"])

    def test_legacy_code_copied_unchanged_without_config(self):
        legacy = os.path.join(self.funcs, "legacy", "my-theme-api-functions")
        self.assertEqual(sorted(os.listdir(legacy)), ["helpers.js", "quote.js", "update.js"])
        with open(os.path.join(legacy, "update.js")) as a, \
                open(os.path.join(BACKUP, "my-theme", "api.functions", "update.js")) as b:
            self.assertEqual(a.read(), b.read())

    def test_package_json_gets_preloaded_axios(self):
        with open(os.path.join(self.funcs, "package.json")) as fh:
            self.assertEqual(json.load(fh)["dependencies"], {"axios": "^0.19.2"})

    def test_report(self):
        self.assertIn("| /_hcms/api/quote | /hs/serverless/quote | GET, POST |", self.report)
        self.assertIn("hs secret add API_BASE", self.report)
        self.assertNotIn("hs secret add EXAMPLE_API_KEY", self.report)
        self.assertIn("quote.js:3: context.limits", self.report)
        self.assertIn("templates/home.html:2  /_hcms/api/quote", self.report)
        self.assertTrue(os.path.isfile(os.path.join(self.project, "MIGRATION.md")))

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_adapter_returns_what_sendResponse_got(self):
        script = ("const q=require('./quote.js');q.main({params:{name:['Ada']},limits:{timeRemaining:5000}})"
                  ".then(r=>console.log(JSON.stringify(r)))")
        out = subprocess.run(["node", "-e", script], cwd=self.funcs, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(out.stdout), {"statusCode": 200, "body": {"quote": "Hello, Ada"},
                                                  "headers": {"Cache-Control": "no-store"}})

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_adapter_rejects_on_throw(self):
        script = "require('./quote.js').main({params:{}}).then(()=>process.exit(1),()=>process.exit(0))"
        self.assertEqual(subprocess.run(["node", "-e", script], cwd=self.funcs).returncode, 0)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_dev_server(self):
        shutil.copy(os.path.join(HERE, "dev-server.js"), self.project)
        with open(os.path.join(self.funcs, "hello-hsmeta.json"), "w") as fh:
            json.dump({"uid": "hello", "type": "app-function", "config": {
                "entrypoint": "/app/functions/hello.js", "secretKeys": ["GREETING"],
                "endpoint": {"path": "members/hello", "methods": ["GET", "POST"]}}}, fh)
        hello = os.path.join(self.funcs, "hello.js")
        with open(hello, "w") as fh:
            fh.write("exports.main = async (c) => ({ statusCode: 200, body: { msg: process.env.GREETING + ', ' + "
                     "(c.params.name || ['friend'])[0], body: c.body } });\n")
        with open(os.path.join(self.project, ".env"), "w") as fh:
            fh.write('GREETING="Hi"\n')
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        srv = subprocess.Popen(["node", "dev-server.js", str(port)], cwd=self.project,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.addCleanup(srv.stdout.close)
        self.addCleanup(srv.wait)
        self.addCleanup(srv.kill)
        srv.stdout.readline()
        base = f"http://127.0.0.1:{port}/hs/serverless/"

        def call(path, method="GET", data=None):
            req = urllib.request.Request(base + path, method=method, data=data,
                                         headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, r.read().decode()
            except urllib.error.HTTPError as e:
                return e.code, e.read().decode()

        self.assertEqual(call("members/hello?name=Ann"), (200, '{"msg":"Hi, Ann","body":{}}'))
        self.assertEqual(call("members/hello", "POST", b'{"a":1}'), (200, '{"msg":"Hi, friend","body":{"a":1}}'))
        with open(hello) as fh:
            code = fh.read()
        with open(hello, "w") as fh:
            fh.write(code.replace("msg:", "message:"))
        self.assertEqual(call("members/hello?name=Ann")[1], '{"message":"Hi, Ann","body":{}}')
        status, text = call("quote?name=Ada")
        self.assertEqual(status, 500)
        self.assertIn("timeRemaining", text)
        self.assertEqual(call("quote", "DELETE")[0], 405)
        self.assertEqual(call("nope")[0], 404)
        self.assertEqual(call("members/hello", "POST", b"a=1"), (400, "send JSON"))

class UnitTests(unittest.TestCase):
    def test_methods(self):
        self.assertEqual(hm.norm_methods(None), ["GET"])
        self.assertEqual(hm.norm_methods("post"), ["POST"])
        self.assertEqual(hm.norm_methods(["get", "POST", "GET"]), ["GET", "POST"])

    def test_uid_unique(self):
        used = set()
        self.assertEqual(hm.uid_for("a/b", used), "a_b")
        self.assertEqual(hm.uid_for("a-b", used), "a_b_2")

    def test_duplicate_paths_and_missing_files(self):
        with tempfile.TemporaryDirectory() as d:
            for folder in ("t1/x.functions", "t2/y.functions"):
                os.makedirs(os.path.join(d, folder))
                with open(os.path.join(d, folder, "serverless.json"), "w") as fh:
                    json.dump({"endpoints": {"same": {"file": "f.js"}, "gone": {"file": "nope.js"}}}, fh)
                open(os.path.join(d, folder, "f.js"), "w").close()
            plan = hm.read_backup(d)
            self.assertEqual(len(plan.endpoints), 2)
            self.assertTrue(any("defined in both" in p for p in plan.problems))
            self.assertEqual(sum("missing file" in p for p in plan.problems), 2)

    def test_requires_project(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(SystemExit):
                hm.migrate(BACKUP, d)

    def test_body_warning(self):
        self.assertTrue(hm.CODE_WARNINGS[4][0].search("if (!context.body) return;"))


if __name__ == "__main__":
    unittest.main()
