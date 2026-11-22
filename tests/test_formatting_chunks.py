import html
from html.parser import HTMLParser
import unittest
from hermes_max.formatting import chunk_text, markdown_to_html


class Visible(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text = ''
        self.stack = []
        self.links = []
    def handle_starttag(self, tag, attrs):
        self.stack.append(tag)
        if tag == 'a': self.links.append(dict(attrs)['href'])
    def handle_endtag(self, tag):
        assert self.stack.pop() == tag
    def handle_data(self, data): self.text += data


class FormattingTests(unittest.TestCase):
    def test_long_nested_anchor_preserves_all_unicode_and_destinations(self):
        text = '😀& mail ' * 1200
        url = 'https://example.test/mail?a=1&b=2'
        chunks = chunk_text('<b>prefix <a href="'+html.escape(url, quote=True)+'">'+html.escape(text)+'</a> suffix</b>', format='html')
        visible = ''
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 4000)
            parser = Visible(); parser.feed(chunk); parser.close()
            self.assertEqual(parser.stack, [])
            self.assertTrue(all(link == url for link in parser.links))
            visible += parser.text
        self.assertEqual(visible, 'prefix '+text+' suffix')

    def test_markdown_links_and_plain_no_truncation(self):
        content = '**hello** [mail](https://example.test/m) `x < y`'
        result = markdown_to_html(content)
        parser = Visible(); parser.feed(result)
        self.assertEqual(parser.text, 'hello mail x < y')
        self.assertEqual(parser.links, ['https://example.test/m'])
        self.assertEqual(''.join(chunk_text('😀'*9000, format='plain')), '😀'*9000)

    def test_full_documented_markdown_dialect_and_nested_link(self):
        source = '# Header\n++under++ ^^mark^^ **bold *italic***\n> quote\n`one\ntwo` [nested](https://example.test/a_(b))'
        result = markdown_to_html(source)
        for tag in ('<h1>Header</h1>', '<u>under</u>', '<mark>mark</mark>', '<b>bold <i>italic</i></b>', '<blockquote>quote</blockquote>', '<code>one two</code>'):
            self.assertIn(tag, result)
        parser = Visible(); parser.feed(result)
        self.assertEqual(parser.links, ['https://example.test/a_(b)'])
        chunks = chunk_text('<ins>x</ins><mark>y</mark><h1>z</h1>', format='html')
        self.assertEqual(len(chunks), 1)

    def test_unsafe_markup_and_impossible_anchor_fail_explicitly(self):
        for source in ('<a href="javascript:alert(1)">x</a>', '<b>x</i>', '<script>x</script>', '<a href="https://x.test/'+ 'a'*4000 +'">x</a>'):
            with self.assertRaises(ValueError): chunk_text(source, format='html')
        self.assertEqual(chunk_text(''), [])
