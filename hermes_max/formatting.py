"""MAX HTML conversion and lossless bounded chunks (code-point/wire length).

Markdown input is converted to HTML; send its chunks with format='html'.
Unsupported/malformed HTML fails explicitly rather than losing content.
"""
import html
from html.parser import HTMLParser
import re
from urllib.parse import urlsplit

_TAGS = {'b', 'strong', 'i', 'em', 'u', 'ins', 'mark', 's', 'del', 'code', 'pre', 'a', 'blockquote', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}


def _link(url):
    parsed = urlsplit(url)
    if parsed.scheme not in {'https', 'http', 'mailto', 'max'} or (parsed.scheme in {'https', 'http'} and not parsed.netloc):
        raise ValueError('unsupported link destination')
    if any(ord(c) < 32 for c in url):
        raise ValueError('invalid link destination')
    return html.escape(url, quote=True)


class _Tokens(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tokens = []
        self.stack = []

    def handle_starttag(self, tag, attrs):
        if tag == 'br':
            self.tokens.append(('text', '\n')); return
        if tag not in _TAGS:
            raise ValueError('unsupported HTML tag')
        attributes = dict(attrs)
        if tag == 'a':
            if set(attributes) != {'href'} or len(attrs) != 1 or not attributes['href']:
                raise ValueError('anchor requires one href')
            opening = '<a href="' + _link(attributes['href']) + '">'
        else:
            if attrs:
                raise ValueError('unsupported HTML attributes')
            opening = '<' + tag + '>'
        self.stack.append(tag)
        self.tokens.append(('open', (tag, opening)))

    def handle_endtag(self, tag):
        if not self.stack or self.stack.pop() != tag:
            raise ValueError('unbalanced HTML')
        self.tokens.append(('close', tag))

    def handle_startendtag(self, tag, attrs):
        if tag != 'br' or attrs:
            raise ValueError('unsupported self-closing tag')
        self.tokens.append(('text', '\n'))

    def handle_data(self, data):
        self.tokens.append(('text', data))

    def handle_comment(self, data):
        raise ValueError('HTML comments unsupported')

    def handle_decl(self, decl):
        raise ValueError('HTML declarations unsupported')


_MARKDOWN = re.compile(
    r'(?P<escape>\\[\\`*_[\]()~+^#>])'
    r'|(?P<fenced>```(?:[^\n`]*\n)?[\s\S]*?```)'
    r'|(?P<code>`[^`]+`)'
    r'|(?P<link>\[[^\]\n]+\]\((?:[^()\s]|\([^()\s]*\))+\))'
    r'|(?P<bold>\*\*[\s\S]+?\*\*(?!\*)|__[\s\S]+?__(?!_))'
    r'|(?P<strike>~~[^~]+~~)|(?P<underline>\+\+[^+]+\+\+)|(?P<mark>\^\^[^^]+\^\^)'
    r'|(?P<italic>\*[^*\n]+\*|_[^_\n]+_)'
    r'|(?P<heading>^#{1,6}[ \t]+[^\n]*)|(?P<quote>^>[ \t]?[^\n]*)', re.MULTILINE)


def markdown_to_html(text, _depth=0):
    """Convert the documented MAX dialect, escaping raw HTML.

    Supports links/mentions, emphasis, underline, highlight, headings, quotes
    and code. Unrecognized syntax remains visible. This is not CommonMark.
    """
    if _depth > 16:
        raise ValueError('Markdown nesting exceeded')
    result, position = [], 0
    for match in _MARKDOWN.finditer(text):
        result.append(html.escape(text[position:match.start()], quote=False))
        kind, value = match.lastgroup, match.group()
        assert kind is not None
        if kind == 'escape':
            rendered = html.escape(value[1:], quote=False)
        elif kind == 'fenced':
            content = re.sub(r'^```[^\n`]*\n', '', value[:-3])
            if content.startswith('```'):
                content = content[3:]
            rendered = '<pre>'+html.escape(content, quote=False)+'</pre>'
        elif kind == 'code':
            rendered = '<code>'+html.escape(re.sub(r'\s*\n\s*', ' ', value[1:-1]), quote=False)+'</code>'
        elif kind == 'link':
            label, url = value[1:-1].split('](', 1)
            rendered = '<a href="'+_link(url)+'">'+markdown_to_html(label, _depth+1)+'</a>'
        elif kind == 'heading':
            marker, content = value.split(maxsplit=1)
            tag = 'h'+str(len(marker))
            rendered = '<'+tag+'>'+markdown_to_html(content, _depth+1)+'</'+tag+'>'
        elif kind == 'quote':
            content = value[2:] if value.startswith('> ') else value[1:]
            rendered = '<blockquote>'+markdown_to_html(content, _depth+1)+'</blockquote>'
        else:
            tag = {'bold':'b','strike':'s','underline':'u','mark':'mark','italic':'i'}[kind]
            width = 1 if kind == 'italic' else 2
            rendered = '<'+tag+'>'+markdown_to_html(value[width:-width], _depth+1)+'</'+tag+'>'
        result.append(rendered)
        position = match.end()
    result.append(html.escape(text[position:], quote=False))
    return ''.join(result)


def chunk_text(text, *, format='plain', limit=4000):
    """Return complete chunks <= limit including all serialized HTML markup.

    Anchors may span chunks: every piece retains the original destination.
    An anchor URL or nested wrapper too large to fit fails explicitly.
    """
    if not isinstance(text, str) or not isinstance(limit, int) or not 1 <= limit <= 4000:
        raise ValueError('invalid text or chunk limit')
    if format == 'plain':
        return [text[i:i+limit] for i in range(0, len(text), limit)]
    if format == 'markdown':
        text = markdown_to_html(text)
    elif format != 'html':
        raise ValueError('unsupported text format')
    parser = _Tokens(); parser.feed(text); parser.close()
    if parser.stack:
        raise ValueError('unclosed HTML')
    chunks, current, stack = [], '', []
    has_content = False

    def closings():
        return ''.join('</'+tag+'>' for tag, _ in reversed(stack))

    def flush():
        nonlocal current, has_content
        if has_content:
            chunks.append(current+closings())
        current = ''.join(opening for _, opening in stack)
        has_content = False

    for kind, value in parser.tokens:
        if kind == 'open':
            tag, opening = value
            if len(current)+len(opening)+len(closings())+len(tag)+3+1 > limit:
                flush()
            if len(current)+len(opening)+len(closings())+len(tag)+3+1 > limit:
                raise ValueError('HTML wrappers exceed chunk limit')
            current += opening
            stack.append(value)
        elif kind == 'close':
            stack.pop()
            current += '</'+value+'>'
        else:
            for char in value:
                encoded = html.escape(char, quote=False)
                if len(current)+len(encoded)+len(closings()) > limit:
                    flush()
                if len(current)+len(encoded)+len(closings()) > limit:
                    raise ValueError('HTML wrappers exceed chunk limit')
                current += encoded
                has_content = True
    flush()
    return chunks


split_text = chunk_text
