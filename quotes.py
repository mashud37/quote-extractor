"""Pull the passages marked in a PDF out as quotes, one text file per PDF. A mark is a reader highlight or underline, or a margin bar with brackets."""
import collections
import re
import sys
import unicodedata
from pathlib import Path

import pymupdf

HERE = Path(__file__).parent
INPUT = HERE / "input"
OUTPUT = HERE / "output"
INK_MIN_COLOR_SPREAD = 0.2
TEXT_MARKS = {
    pymupdf.PDF_ANNOT_HIGHLIGHT: "highlight",
    pymupdf.PDF_ANNOT_UNDERLINE: "underline",
    pymupdf.PDF_ANNOT_SQUIGGLY: "underline",
}
BAR_MIN_HEIGHT = 20
BAR_MAX_WIDTH = 12
BRACKET_REACH = 20
LINE_TOLERANCE = 5
SPACE_MIN_GAP = 0.12
UNDERLINE_GAP_WORDS = 3
PAGE_NUMBER_ZONE = 70
PAGE_NUMBER_MIN_PAGES = 3


def is_colored(color):
    return bool(color) and len(color) == 3 and max(color) - min(color) > INK_MIN_COLOR_SPREAD


def merge_touching(rects, gap):
    groups = []
    for rect in rects:
        touching = [group for group in groups if (group + (-gap, -gap, gap, gap)).intersects(rect)]
        if touching:
            touching[0].include_rect(rect)
        else:
            groups.append(pymupdf.Rect(rect))
    return groups


def pen_strokes(page):
    """Each coloured stroke drawn into the page and each stroke of a pen annotation, as its area and colour."""
    annotation_areas = [annotation.rect for annotation in page.annots()]
    strokes = []
    for drawing in page.get_drawings():
        color = drawing.get("fill") or drawing.get("color")
        drawn_by_annotation = any(area.contains(drawing["rect"]) for area in annotation_areas)
        if is_colored(color) and not drawn_by_annotation:
            strokes.append({"rect": drawing["rect"], "color": color, "is_annotation": False})
    for annotation in page.annots(types=[pymupdf.PDF_ANNOT_INK]):
        for points in annotation.vertices:
            rect = pymupdf.Rect(points[0], points[0])
            for point in points:
                rect.include_point(point)
            strokes.append({"rect": rect + (-0.5, -0.5, 0.5, 0.5), "color": annotation.colors["stroke"], "is_annotation": True})
    return strokes


def find_ink(page, plain_words):
    """The pen marks on a page by kind: margin bars, brackets (other strokes in a bar's colour) and underlines (long flat pen annotations)."""
    real_words = [word for word in plain_words if sum(char.isalnum() for char in word[4]) > 1]
    margin_start = max([word[2] for word in real_words], default=0) - 2
    bars = []
    underlines = []
    others = []
    for stroke in pen_strokes(page):
        rect = stroke["rect"]
        if rect.width < BAR_MAX_WIDTH and rect.height >= BAR_MIN_HEIGHT and rect.x0 >= margin_start:
            bars.append(stroke)
        elif stroke["is_annotation"] and rect.width > 3 * rect.height:
            underlines.append(rect)
        else:
            others.append(stroke)
    bar_colors = [bar["color"] for bar in bars]
    brackets = [stroke["rect"] for stroke in others if stroke["color"] in bar_colors]
    return merge_touching([bar["rect"] for bar in bars], 1), merge_touching(brackets, 3), underlines


def line_words(line):
    """The words of one text line. A gap between letters starts a word where a space is stored, or anywhere when the line stores no spaces at all."""
    sized_chars = []
    for span in line["spans"]:
        sized_chars.extend((char, span["size"]) for char in span["chars"])
    spaces_lost = not any(char["c"].isspace() for char, size in sized_chars)
    words = []
    space_seen = False
    for char, size in sized_chars:
        if char["c"].isspace():
            space_seen = True
            continue
        left, top, right, bottom = char["bbox"]
        is_gap = bool(words) and left - words[-1]["x1"] > SPACE_MIN_GAP * size
        if not words or (is_gap and (space_seen or spaces_lost)):
            words.append({"x0": left, "y0": top, "x1": right, "y1": bottom, "text": "", "ends_line": False})
        word = words[-1]
        word["y0"] = min(word["y0"], top)
        word["x1"] = right
        word["y1"] = max(word["y1"], bottom)
        word["text"] += char["c"]
        space_seen = False
    if words:
        words[-1]["ends_line"] = True
    return words


def read_words(page):
    """The page's words built from single letters, so a space with no real gap behind it (a split ligature) does not break a word."""
    words = []
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", []):
            words.extend(line_words(line))
    return words


def word_rect(word):
    return pymupdf.Rect(word["x0"], word["y0"], word["x1"], word["y1"])


def is_ink_word(word, ink_rects):
    if sum(char.isalnum() for char in word["text"]) > 1:
        return False
    word_box = word_rect(word)
    for rect in ink_rects:
        if (word_box & rect).get_area() > word_box.get_area() / 2:
            return True
    return False


def nearest_bracket(brackets, bar_edge, edge_name, skip=None):
    best = None
    best_gap = BRACKET_REACH + 1
    for bracket in brackets:
        gap = abs(getattr(bracket, edge_name) - bar_edge)
        if bracket is not skip and gap < best_gap:
            best = bracket
            best_gap = gap
    return best


def is_after(word, start_y, start_x):
    middle_y = (word["y0"] + word["y1"]) / 2
    if abs(middle_y - start_y) > LINE_TOLERANCE:
        return middle_y > start_y
    return (word["x0"] + word["x1"]) / 2 >= start_x


def is_before(word, end_y, end_x):
    middle_y = (word["y0"] + word["y1"]) / 2
    if abs(middle_y - end_y) > LINE_TOLERANCE:
        return middle_y < end_y
    return (word["x0"] + word["x1"]) / 2 <= end_x


def bar_quotes(bars, brackets, words, page_number):
    """One quote per margin bar, running from the bracket at its top to the bracket at its bottom."""
    quotes = []
    for bar in bars:
        start = nearest_bracket(brackets, bar.y0, "y0")
        end = nearest_bracket(brackets, bar.y1, "y1", skip=start)
        start_y, start_x = bar.y0, -1000
        if start is not None:
            start_y, start_x = (start.y0 + start.y1) / 2, start.x0
        end_y, end_x = bar.y1, 10000
        if end is not None:
            end_y, end_x = (end.y0 + end.y1) / 2, end.x1
        chosen = [word for word in words if is_after(word, start_y, start_x) and is_before(word, end_y, end_x)]
        if chosen:
            quotes.append({"page": page_number, "mark_type": "bracket_pair", "words": chosen, "open_start": start is None, "open_end": end is None})
    return quotes


def text_mark_quotes(text_marks, words, page_number):
    """One quote per reader highlight or underline: the words whose middle lies inside the marked area."""
    quotes = []
    for annotation in text_marks:
        corners = annotation.vertices
        areas = [pymupdf.Quad(corners[first:first + 4]).rect for first in range(0, len(corners), 4)]
        chosen = []
        for word in words:
            middle = pymupdf.Point((word["x0"] + word["x1"]) / 2, (word["y0"] + word["y1"]) / 2)
            if any(area.contains(middle) for area in areas):
                chosen.append(word)
        if chosen:
            quotes.append({"page": page_number, "mark_type": TEXT_MARKS[annotation.type[0]], "words": chosen, "open_start": False, "open_end": False})
    return quotes


def is_underlined(word, underlines):
    middle_x = (word["x0"] + word["x1"]) / 2
    middle_y = (word["y0"] + word["y1"]) / 2
    for line in underlines:
        line_y = (line.y0 + line.y1) / 2
        if line.x0 <= middle_x <= line.x1 and middle_y < line_y <= word["y1"] + LINE_TOLERANCE:
            return True
    return False


def underline_quotes(underlines, words, page_number):
    """One quote per run of words underlined by pen, running on over a gap of a few words between two strokes."""
    runs = []
    for position, word in enumerate(words):
        if not is_underlined(word, underlines):
            continue
        if runs and position - runs[-1][-1] <= UNDERLINE_GAP_WORDS + 1:
            runs[-1].append(position)
        else:
            runs.append([position])
    quotes = []
    for run in runs:
        chosen = words[run[0]:run[-1] + 1]
        quotes.append({"page": page_number, "mark_type": "pen_underline", "words": chosen, "open_start": False, "open_end": False})
    return quotes


def page_quotes(page, page_number, plain_words):
    """The quotes on one page in reading order. A bar without brackets is dropped when a more exact mark covers its text."""
    bars, brackets, underlines = find_ink(page, plain_words)
    text_marks = list(page.annots(types=list(TEXT_MARKS)))
    if not bars and not underlines and not text_marks:
        return []
    words = [word for word in read_words(page) if not is_ink_word(word, bars + brackets)]
    exact = text_mark_quotes(text_marks, words, page_number) + underline_quotes(underlines, words, page_number)
    exact_words = set()
    for quote in exact:
        exact_words.update(id(word) for word in quote["words"])
    quotes = exact
    for quote in bar_quotes(bars, brackets, words, page_number):
        has_brackets = not (quote["open_start"] and quote["open_end"])
        if has_brackets or not any(id(word) in exact_words for word in quote["words"]):
            quotes.append(quote)
    return sorted(quotes, key=lambda quote: quote["words"][0]["y0"])


def join_across_pages(quotes):
    joined = []
    for quote in quotes:
        follows = joined and joined[-1]["open_end"] and quote["open_start"] and quote["page"] - joined[-1]["last_page"] <= 1
        if follows:
            joined[-1]["words"] = joined[-1]["words"] + quote["words"]
            joined[-1]["open_end"] = quote["open_end"]
        else:
            joined.append(quote)
        joined[-1]["last_page"] = quote["page"]
    return joined


def join_lines(words):
    """The words as one text, with a word hyphenated over a line end put back together."""
    text = ""
    at_line_end = False
    for word in words:
        if text.endswith("­") or (at_line_end and text.endswith("-") and word["text"][0].islower()):
            text = text[:-1] + word["text"]
        elif text:
            text = text + " " + word["text"]
        else:
            text = word["text"]
        at_line_end = word["ends_line"]
    return text


def letters(text):
    return "".join(char for char in text.lower() if char.isalpha())


def is_split_word(pieces, word_counts):
    """True when the pieces joined are a word the document uses more often than it uses the rarest piece alone."""
    for piece in pieces[:-1]:
        if not piece[-1].isalpha():
            return False
    for piece in pieces[1:]:
        if not piece[0].isalpha():
            return False
    rarest_piece = min(word_counts[letters(piece)] for piece in pieces)
    return word_counts[letters("".join(pieces))] > rarest_piece


def rejoin_split_words(text, word_counts):
    pieces = text.split(" ")
    words = []
    position = 0
    while position < len(pieces):
        taken = 1
        for length in (4, 3, 2):
            group = pieces[position:position + length]
            if len(group) == length and is_split_word(group, word_counts):
                taken = length
                break
        words.append("".join(pieces[position:position + taken]))
        position += taken
    return " ".join(words)


def printed_offsets(page, page_number, plain_words):
    """For each number printed at the top or bottom of a page, how far it runs ahead of the PDF's own page count."""
    offsets = set()
    for word in plain_words:
        in_margin = word[3] < PAGE_NUMBER_ZONE or word[1] > page.rect.height - PAGE_NUMBER_ZONE
        if in_margin and word[4].isdecimal():
            offsets.add(int(word[4]) - page_number)
    return offsets


def extract(document):
    """Every quote in an opened PDF as a list of rows. The page is the PDF's page label, else the printed page number, else the page count."""
    word_counts = collections.Counter()
    offset_votes = collections.Counter()
    quotes = []
    for page_number, page in enumerate(document, 1):
        plain_words = page.get_text("words")
        for word in plain_words:
            word_counts.update(letters(part) for part in re.split(r"[-/–—]", word[4]))
        offset_votes.update(printed_offsets(page, page_number, plain_words))
        for quote in page_quotes(page, page_number, plain_words):
            quote["label"] = page.get_label()
            quotes.append(quote)
    offset, pages_agreeing = (offset_votes.most_common(1) or [(0, 0)])[0]
    if pages_agreeing < PAGE_NUMBER_MIN_PAGES:
        offset = 0
    rows = []
    for quote in join_across_pages(quotes):
        text = rejoin_split_words(join_lines(quote["words"]), word_counts)
        text = unicodedata.normalize("NFKC", text)
        page_shown = str(quote["page"] + offset)
        if quote["label"] and quote["label"] != str(quote["page"]):
            page_shown = quote["label"]
        rows.append({"page": page_shown, "mark_type": quote["mark_type"], "text": text})
    return rows


def extract_files(paths):
    OUTPUT.mkdir(exist_ok=True)
    for number, path in enumerate(paths, 1):
        print(f"[{number}/{len(paths)}] {path.name}", file=sys.stderr)
        if not path.exists():
            raise SystemExit(f"No such file: {path}. Run `python quotes.py extract` to take every PDF in {INPUT}.")
        rows = extract(pymupdf.open(path))
        print(f"  {len(rows)} quotes", file=sys.stderr)
        blocks = [path.stem] + [f'"{row["text"]}" ({row["page"]})' for row in rows]
        text_path = OUTPUT / (path.stem + ".txt")
        text_path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")
        print(text_path)


def check():
    """Draw four small pages, one per marking style, and compare the quotes with the known right answers."""
    document = pymupdf.open()

    page = document.new_page()
    page.insert_text((72, 100), "Before the quote. Trust is a firm be-")
    page.insert_text((72, 114), "lief in the reli ability of someone. Not this.")
    page.insert_text((72, 128), "Reliability is not a quote, and reliability is no quote.")
    first = page.search_for("Trust")[0]
    last = page.search_for("someone.")[0]
    green = (0, 0.6, 0.2)
    page.draw_rect((60, first.y0, 62, first.y1), color=None, fill=(0.35, 0.5, 0.74))
    page.draw_rect((first.x0 - 3, first.y0, first.x0 - 1, first.y1), color=None, fill=green)
    page.draw_rect((last.x1 + 1, last.y0, last.x1 + 3, last.y1), color=None, fill=green)
    page.draw_rect((500, first.y0, 502, last.y1), color=None, fill=green)

    page = document.new_page()
    page.insert_text((72, 100), "Nobody marked this. A highlight is a quote too, even")
    page.insert_text((72, 114), "over two lines. An underline is one as well. Not this.")
    page.add_highlight_annot(page.search_for("A highlight is a quote too, even over two lines.", quads=True))
    page.add_underline_annot(page.search_for("An underline is one as well.", quads=True))

    page = document.new_page()
    page.insert_text((72, 100), "Skip this. A pen stroke may have any")
    page.insert_text((72, 114), "colour and be an annotation. Skip that.")
    first = page.search_for("A pen")[0]
    last = page.search_for("annotation.")[0]
    page.add_ink_annot([[(first.x0 - 2, first.y0), (first.x0 - 2, first.y1)]])
    page.add_ink_annot([[(last.x1 + 2, last.y0), (last.x1 + 2, last.y1)]])
    page.add_ink_annot([[(500, first.y0), (500, last.y1)]])

    page = document.new_page()
    page.insert_text((72, 100), "Not underlined. Underlining by hand is")
    page.insert_text((72, 114), "the fourth style here. Not underlined.")
    first = page.search_for("Underlining")[0]
    last = page.search_for("style here.")[0]
    page.add_ink_annot([[(first.x0, first.y1), (first.x1, first.y1 + 1)]])
    page.add_ink_annot([[(first.x1 + 30, first.y1 + 1), (first.x1 + 80, first.y1)]])
    page.add_ink_annot([[(72, last.y1 + 1), (last.x1, last.y1)]])
    page.add_ink_annot([[(500, first.y0), (500, last.y1)]])

    for page_number, page in enumerate(document, 1):
        page.insert_text((290, 800), str(40 + page_number))

    found = [(row["mark_type"], row["page"], row["text"]) for row in extract(document)]
    expected = [
        ("bracket_pair", "41", "Trust is a firm belief in the reliability of someone."),
        ("highlight", "42", "A highlight is a quote too, even over two lines."),
        ("underline", "42", "An underline is one as well."),
        ("bracket_pair", "43", "A pen stroke may have any colour and be an annotation."),
        ("pen_underline", "44", "Underlining by hand is the fourth style here."),
    ]
    if found != expected:
        raise SystemExit(f"check FAILED\n  expected {expected}\n  found    {found}")
    print("check passed: 5 quotes from pen marks, a highlight, an underline, pen annotations and pen underlining")


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action == "check":
        check()
    elif action == "extract":
        extract_files([Path(name) for name in sys.argv[2:]] or sorted(INPUT.glob("*.pdf")))
    else:
        raise SystemExit("Usage: python quotes.py extract [file.pdf ...]   (no file: every PDF in input/)\n       python quotes.py check")
