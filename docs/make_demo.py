"""Draw demo.svg from terminal output. Run: python3 docs/make_demo.py

The text below is copied from real runs. Waiting time is cut and long paths and
repeated lines are left out.
"""

from html import escape
from pathlib import Path

# (seconds, style, text)
BEFORE = ("Before: opencode with a local model, no way out to the internet", [
    (0.3, "cmd", '$ airgap-kit watch -- opencode run "Say goodbye instead of hello"'),
    (1.2, "dim", "→ Read hello.txt"),
    (2.6, "bad", "  (nothing more: it is stuck at its first search)"),
    (3.6, "out", "3 outbound attempt(s) blocked and recorded:"),
    (3.8, "bad", "   2.00s  tcp   models.opencode.ai:443"),
    (4.0, "bad", "   3.87s  tcp   registry.npmjs.org:443"),
    (4.2, "bad", "   4.93s  tcp   github.com:443"),
])
AFTER = ("After: installed from the bundle, in a container started with --network none", [
    (5.6, "cmd", "$ ./install.sh && airgap-agent check"),
    (6.4, "good", "1. Installed files   ok, every file matches its checksum"),
    (7.0, "good", "2. Model             ok, qwen3.5-4b answers at 5.0 tokens per second"),
    (7.6, "good", "3. Network           ok, nothing tried to leave"),
    (8.8, "cmd", '$ airgap-agent run "The tests in test_prices.py fail. Find the bug, fix it and run the tests."'),
    (9.8, "dim", "→ Read test_prices.py   → Read prices.py   ← Edit prices.py"),
    (10.4, "bad", "-    return amount - percent"),
    (10.6, "good", "+    return amount - amount * percent / 100"),
    (11.6, "good", "Ran 3 tests in 0.003s   OK"),
])
SPEED, TOTAL, WIDTH, LINE = 2, 24, 860, 23

out, rules, y = [], [], 0
for title, lines in (BEFORE, AFTER):
    height = 48 + LINE * len(lines)
    out.append(f'<rect x="1" y="{y + 1}" width="{WIDTH - 2}" height="{height}" rx="10" fill="#0d1117" stroke="#30363d"/>')
    out.append(f'<text x="20" y="{y + 27}" class="title">{escape(title)}</text>')
    for n, (at, style, text) in enumerate(lines):
        name = f"l{len(rules)}"
        share = at / SPEED / TOTAL * 100
        rules.append(f"@keyframes {name}{{0%,{share:.1f}%{{opacity:0}}{share + 0.5:.1f}%,100%{{opacity:1}}}}"
                     f".{name}{{animation:{name} {TOTAL}s infinite}}")
        out.append(f'<text x="20" y="{y + 54 + LINE * n}" class="{style} {name}" xml:space="preserve">{escape(text)}</text>')
    y += height + 14

style = ("text{font:14px ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;fill:#c9d1d9}"
         ".title{font:600 14px system-ui,sans-serif;fill:#8b949e}.cmd{fill:#f0f6fc;font-weight:600}"
         ".dim{fill:#8b949e}.good{fill:#56d364}.bad{fill:#ff7b72}" + "".join(rules)
         + "@media (prefers-reduced-motion:reduce){text{animation:none!important}}")
Path(__file__).with_name("demo.svg").write_text(
    f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {y - 10}" width="{WIDTH}" height="{y - 10}" role="img">'
    f"<title>Before and after: the agent with the network off</title><style>{style}</style>"
    + "".join(out) + "</svg>\n", encoding="utf-8")
