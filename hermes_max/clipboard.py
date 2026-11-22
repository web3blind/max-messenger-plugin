"""Clipboard keyboards for ordinary formatted MAX messages, no callback authority."""
from html.parser import HTMLParser
import re
from .formatting import _MARKDOWN, markdown_to_html


class _VisibleCode(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.position = 0
        self.capture = None
        self.depth = 0
        self.spans = []

    def handle_starttag(self, tag, attrs):
        if tag == 'br':
            self.handle_data('\n')
        elif self.capture is not None:
            self.depth += 1
        elif tag in {'pre', 'code'}:
            self.capture = [tag, []]
            self.depth = 1

    def handle_endtag(self, tag):
        if self.capture is None:
            return
        self.depth -= 1
        if not self.depth:
            kind, parts = self.capture
            self.spans.append((self.position, kind, ''.join(parts)))
            self.capture = None

    def handle_data(self, data):
        self.position += len(data)
        if self.capture is not None:
            self.capture[1].append(data)


def code_keyboards(content, chunks, *, format='markdown'):
    """Attach one full-code button where its block ends, even across chunks."""
    result: list[dict | None] = [None for _ in chunks]
    if format not in {'markdown', 'html'}:
        return result
    languages = []
    if format == 'markdown':
        for match in _MARKDOWN.finditer(content):
            if match.lastgroup == 'fenced':
                header = re.match(r'^```([^\n`]*)\n', match.group())
                words = header[1].strip().split() if header else []
                languages.append(words[0] if words else 'text')
    original = _VisibleCode()
    original.feed(markdown_to_html(content) if format == 'markdown' else content)
    planned = []
    pre_index = 0
    for end, kind, payload in original.spans:
        if kind == 'pre':
            label = languages[pre_index] if pre_index < len(languages) else 'text'
            pre_index += 1
        else:
            label = payload if len(payload) <= 128 and '\n' not in payload else 'text'
        # Never present a truncated or partial code block as a complete copy.
        if not payload or len(payload) > 1024 or '\x00' in payload:
            continue
        if not 1 <= len(label) <= 128:
            label = 'text'
        planned.append((end, {'type':'clipboard', 'text':label, 'payload':payload}))
    total = 0
    consumed = 0
    for index, chunk in enumerate(chunks):
        parser = _VisibleCode()
        parser.feed(chunk)
        total += parser.position
        buttons = []
        while consumed < len(planned) and planned[consumed][0] <= total:
            buttons.append(planned[consumed][1])
            consumed += 1
        if buttons:
            # MAX accepts at most 30 rows of seven clipboard buttons.
            buttons = buttons[:210]
            result[index] = {'type':'inline_keyboard', 'payload':{'buttons':[buttons[n:n+7] for n in range(0,len(buttons),7)]}}
    return result
