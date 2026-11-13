"""Layout checks for this project: the trader pack lives in .claude/skills/."""

import json
import os
import re
import unittest

from _load import ROOT, REPO

SKILLS = ["trader-copycat", "trader-news", "trader-budget", "trader-pelosi", "trader-analyst",
          "trader-screener", "trader-risk", "trader-broker", "trader-tax", "trader-alerts",
          "trader-rebalance", "trader-etoro"]
# skills that can lead to an order carry the safety block
ORDER_PATH = ["trader-copycat", "trader-budget", "trader-pelosi", "trader-risk", "trader-broker",
              "trader-tax", "trader-alerts", "trader-rebalance", "trader-etoro"]


def frontmatter(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    return (m.group(1) if m else ""), text


def every_text_file():
    for base, dirs, files in os.walk(REPO):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", "trader")]
        for f in files:
            if f.endswith((".md", ".py", ".json", ".csv", ".txt", ".xml")) or f == "LICENSE":
                yield os.path.join(base, f)


class Repo(unittest.TestCase):
    def test_twelve_skill_folders(self):
        found = sorted(d for d in os.listdir(ROOT)
                       if os.path.isfile(os.path.join(ROOT, d, "SKILL.md")))
        self.assertEqual(found, sorted(SKILLS))

    def test_frontmatter_name_and_description(self):
        for s in SKILLS:
            fm, text = frontmatter(os.path.join(ROOT, s, "SKILL.md"))
            self.assertIn("name: %s\n" % s, fm + "\n", s)
            self.assertRegex(fm, r"description: ", s)
            self.assertGreater(len(fm), 200, "%s description is too thin" % s)
            self.assertGreater(len(text.splitlines()), 60, s)

    def test_order_path_skills_carry_the_safety_rule(self):
        for s in ORDER_PATH:
            _, text = frontmatter(os.path.join(ROOT, s, "SKILL.md"))
            low = " ".join(text.lower().split())
            self.assertIn("not financial advice", low, s)
            self.assertIn("yes", low, s)

    def test_readme_lists_every_skill_and_credits_the_pack(self):
        with open(os.path.join(REPO, "README.md"), encoding="utf-8") as fh:
            readme = " ".join(fh.read().split())
        for s in SKILLS:
            self.assertIn("/" + s, readme, s)
        self.assertIn("https://github.com/Jakeschincariol/trader-skill", readme)
        with open(os.path.join(REPO, "LICENSE"), encoding="utf-8") as fh:
            self.assertIn("Copyright (c) 2026 Jake Schincariol", fh.read())

    def test_account_data_is_never_committed(self):
        with open(os.path.join(REPO, ".gitignore"), encoding="utf-8") as fh:
            ignored = fh.read().split()
        self.assertIn("/trader/", ignored)

    def test_no_em_dashes_and_no_personal_email(self):
        for path in every_text_file():
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            rel = os.path.relpath(path, REPO)
            self.assertNotIn("\u2014", text, rel)
            self.assertNotIn("jakeschincariol" + "@" + "gmail.com", text, rel)

    def test_paper_trading_is_the_default(self):
        for folder in ("trader-budget", "trader-etoro"):
            with open(os.path.join(ROOT, folder, "config.example.json")) as fh:
                cfg = json.load(fh)
            self.assertIs(cfg["paper"], True, folder)
            self.assertIs(cfg.get("allow_options", False), False, folder)
            self.assertIs(cfg.get("allow_margin", False), False, folder)

    def test_etoro_is_this_projects_broker_and_read_only(self):
        with open(os.path.join(ROOT, "trader-etoro", "config.example.json")) as fh:
            self.assertEqual(json.load(fh)["broker"], "etoro")
        with open(os.path.join(ROOT, "trader-etoro", "etoro.py"), encoding="utf-8") as fh:
            src = fh.read()
        for word in ("urllib", "http.client", "socket", "requests"):
            self.assertNotIn("import " + word, src, "etoro.py must not talk to the network")


if __name__ == "__main__":
    unittest.main()
