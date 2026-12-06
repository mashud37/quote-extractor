# quote-extractor

Pulls the passages you marked in a PDF out as quotes. Runs locally; the only package is PyMuPDF.

![A marked page and the quotes the tool writes from it](docs/how-it-works.png)

It reads four kinds of mark:

- a highlight or underline made with a PDF reader's own tools
- underlining by hand with a pen
- a pen bar in the right margin, with a small bracket where the quote starts and one where it ends
- a pen bar in the right margin alone, which takes the whole lines beside it

```
pip install -r requirements.txt
python quotes.py extract            every PDF in input/
python quotes.py extract file.pdf   one PDF
python quotes.py check              a built-in test with known answers
```

Each PDF gives `output/<name>.txt`: the file name on the first line, then each quote in quotation marks with its page in parentheses. The page is the PDF's own page label where it has one, otherwise the number printed on the page, otherwise the page count from the start of the file. A bracketed quote that runs over a page break is joined. Words the PDF stores in pieces ("fi elds", "t hat") are put back together where the document itself shows the whole word.

Not read: highlighter strokes drawn freehand over the text, and scanned pages without a text layer.

The size limits for bars, brackets and underlines are the constants at the top of `quotes.py`.
