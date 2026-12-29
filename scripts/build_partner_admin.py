"""Build a separate admin HTML candidate from the deployed source. Never overwrite."""
import argparse
from html.parser import HTMLParser
from pathlib import Path


class Anchors(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
        self.end = []

    def handle_starttag(self, tag, attrs):
        self.ids.append((tag, dict(attrs).get("id")))

    def handle_endtag(self, tag):
        if tag == "body":
            self.end.append(self.getpos())


SCRIPT = """<script id="partnerStatementLink">
(() => {
  const panel = document.querySelector('#clientTab-partner');
  const title = document.querySelector('#clientTitle');
  const info = panel?.querySelector('#partnerInfo');
  const heading = panel?.querySelector('h3');
  if (!title || !info || !heading) return;
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = 'Проверить комиссии';
  button.style.marginBottom = '12px';
  heading.after(button);
  function currentId() {
    const match = /^Клиент\\s*#([1-9]\\d{0,18})$/.exec(title.textContent.trim());
    if (!match || !/Партнёрский профиль:\\s*[A-Za-z0-9_-]+\\s*(?:$|Статус:)/.test(info.textContent.trim())
        || /Партнёрский профиль:\\s*(нет|none|null)(?:\\s|$)/i.test(info.textContent.trim())) return '';
    return match[1];
  }
  function refresh() {
    const id = currentId();
    button.disabled = !id;
    button.textContent = id ? 'Проверить комиссии № ' + id : 'Проверить комиссии';
  }
  const observer = new MutationObserver(refresh);
  for (const node of [title, info]) {
    observer.observe(node, {childList:true, characterData:true, subtree:true});
  }
  refresh();
  button.addEventListener('click', () => {
    const id = currentId();
    if (id && !button.disabled && button.textContent === 'Проверить комиссии № ' + id) {
      window.open('/api/partner/admin/users/' + id + '/commission-report', '_blank', 'noopener,noreferrer');
    }
  });
})();
</script>
"""


def build(source):
    parser = Anchors()
    parser.feed(source)
    parser.close()
    for tag, name in [('h2', 'clientTitle'), ('div', 'clientTab-partner'), ('div', 'partnerInfo')]:
        if (tag, name) not in parser.ids or sum(i == name for _, i in parser.ids) != 1:
            raise ValueError(f"Missing or ambiguous anchor: {name}")
    if len(parser.end) != 1 or any(i == 'partnerStatementLink' for _, i in parser.ids):
        raise ValueError("Unexpected body or script already installed")
    line, column = parser.end[0]
    offset = sum(len(part) + 1 for part in source.split('\n')[:line - 1]) + column
    return source[:offset] + SCRIPT + source[offset:]


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path)
    cli.add_argument("candidate", type=Path)
    args = cli.parse_args()
    output = build(args.source.read_bytes().decode("utf-8"))
    with args.candidate.open("xb") as dest:
        dest.write(output.encode("utf-8"))
