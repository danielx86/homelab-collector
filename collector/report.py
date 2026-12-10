"""Report lines: (level, area, source, text). ACT / WATCH / OK."""
import re

ORDER = {"ACT": 0, "WATCH": 1, "OK": 2}


class Report:
    def __init__(self, prev_state=None):
        self.lines = []
        self.prev_state = prev_state or {}  # what the last run saved (e.g. camera APs)
        self.state = {}                     # what this run wants saved
        self.details = []                   # (title, markdown) appended under "## Details"
        self.data = {}                      # raw numbers for trend analysis (JSON next to the report)

    def detail(self, title, headers, rows, note=""):
        md = [f"| {' | '.join(headers)} |", "|" + "---|" * len(headers)]
        md += ["| " + " | ".join(str(c).replace("|", "/") for c in r) + " |" for r in rows]
        self.details.append((title, (note + "\n\n" if note else "") + "\n".join(md)))

    def add(self, level, area, source, text):
        assert level in ORDER, level
        self.lines.append((level, area, source, text))

    def section(self, area, source, fn, *args):
        """Run one check; any exception becomes a WATCH line so the run continues."""
        try:
            fn(*args)
        except Exception as e:  # noqa: BLE001
            self.add("WATCH", area, source, f"couldn't check: {type(e).__name__}: {str(e)[:120]}")

    def by_level(self, level):
        return [x for x in self.lines if x[0] == level]

    def sorted(self):
        return sorted(self.lines, key=lambda x: ORDER[x[0]])

    def markdown(self, title):
        act, watch = self.by_level("ACT"), self.by_level("WATCH")
        md = [f"# {title}", "", f"{len(act)} to act on, {len(watch)} to watch.", "",
              "| Area | Level | Source | Detail |", "|---|---|---|---|"]
        md += [f"| {a} | {lv} | {s} | {t.replace('|', '/')} |" for lv, a, s, t in self.sorted()]
        if self.details:
            md += ["", "## Details"]
            for heading, body in self.details:
                md += ["", f"### {heading}", "", body]
        return "\n".join(md) + "\n"


def norm(text):
    """WATCH identity without changing numbers, so '41 %' vs '43 %' is not 'new'."""
    return re.sub(r"[\d.]+", "#", text)
