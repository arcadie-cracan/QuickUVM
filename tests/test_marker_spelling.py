"""A marker written almost right: kept as the marker it is, or refused.

The merger had two patterns for one marker. The validation accepted a begin
marker with a trailing blank; the capture did not. Such a file was "well
formed" and its section was not there: the next generation wrote the default
body over the user's, exit 0, the code in a `.bak` only. A PAIR of markers with
another spacing after `//`, a capital, or a typo in a word was no marker to
either pattern, with the same end; one such marker next to a good one was
refused already, as a stray `end` or an unclosed `begin`.

Now the spacing of a marker is free (blanks and tabs), and a line that reads
like a marker without being one is refused before anything is merged.
"""

from pathlib import Path

import pytest

from quick_uvm.generator import Generator
from quick_uvm.merger import (
    MergeError,
    analyze,
    extract_user_sections,
    fingerprint,
    merge,
    section_fingerprints,
    validate_markers,
)
from quick_uvm.models import ProjectConfig

BEGIN = "  // pragma quickuvm custom hook begin\n"
END = "  // pragma quickuvm custom hook end\n"
MINE = "    int mine_alone = 42;\n"
NEW = "class c;\n" + BEGIN + END + "endclass\n"


def _file(tmp_path: Path, begin: str = BEGIN, end: str = END, body: str = MINE):
    dest = tmp_path / "f.svh"
    dest.write_text("class c;\n" + begin + body + end + "endclass\n", encoding="utf-8")
    return dest


# ---------------------------------------------------------------------------
# The spacing is free
# ---------------------------------------------------------------------------

SPACED = {
    "as the template writes it": (BEGIN, END),
    "begin, a trailing blank": (BEGIN[:-1] + " \n", END),
    "begin, a trailing tab": (BEGIN[:-1] + "\t\n", END),
    "end, trailing blanks": (BEGIN, END[:-1] + "  \n"),
    "no blank after //": (BEGIN.replace("// ", "//"), END.replace("// ", "//")),
    "begin only, no blank after //": (BEGIN.replace("// ", "//"), END),
    "two blanks after //": (BEGIN.replace("// ", "//  "), END.replace("// ", "//  ")),
    "tabs between the words": (
        BEGIN.replace("m c", "m\tc"),
        END.replace("k e", "k\te"),
    ),
    "two blanks before the name": (BEGIN.replace(" hook", "  hook"), END),
    "not indented": (BEGIN.lstrip(), END.lstrip()),
    "a # comment": (BEGIN.replace("//", "#"), END.replace("//", "#")),
}


@pytest.mark.parametrize("begin, end", SPACED.values(), ids=SPACED.keys())
def test_a_marker_keeps_its_section_however_it_is_spaced(tmp_path, begin, end):
    dest = _file(tmp_path, begin, end)
    text = dest.read_text(encoding="utf-8")
    assert validate_markers(text) == []
    # a body runs up to the end marker's comment: its indentation travels with it
    body = MINE + end[: len(end) - len(end.lstrip())]
    assert extract_user_sections(text) == {"hook": body}

    new = NEW.replace("//", "#") if "#" in begin else NEW
    result = merge(dest, new)
    assert result.preserved == ["hook"]
    # the body is the user's, the markers are the template's again
    lead = "#" if "#" in begin else "//"
    assert result.text == (
        f"class c;\n  {lead} pragma quickuvm custom hook begin\n{body}"
        f"{lead} pragma quickuvm custom hook end\nendclass\n"
    )

    status = analyze(dest, new)
    assert status is not None and status.marker_errors == []
    assert status.user_modified == ["hook"]
    # a marker spelt another way than the template's is a difference the next
    # generation writes over: `status` must not call such a file clean
    respelt = (begin, end) != (new.splitlines(True)[1], new.splitlines(True)[2])
    assert status.structure_changed == respelt
    assert not status.clean


def test_status_does_not_call_a_respelt_marker_clean(tmp_path):
    # with the body untouched, the spelling is the only difference: it was hidden
    # by a first cut of this change ("Clean: every file matches the generator"
    # for a file `generate` then rewrote) — and a `//` section turned into `#` is
    # not a comment in SystemVerilog at all
    for begin, end in (
        (BEGIN[:-1] + " \n", END),
        (BEGIN, END[:-1] + "  \n"),
        (BEGIN.replace("//", "#"), END.replace("//", "#")),
    ):
        dest = _file(tmp_path, begin, end, body="")
        status = analyze(dest, NEW)
        assert status is not None and status.structure_changed and not status.clean
    assert analyze(_file(tmp_path, body=""), NEW).clean


def test_what_a_body_is_has_not_moved():
    # the record (`quickuvm_sections.json`) holds fingerprints of bodies: a body
    # starts after the begin marker's line and runs up to the end marker's
    # comment, the indentation in front of it included
    text = "x\n" + BEGIN + "    generated;\n" + END + "y\n"
    assert section_fingerprints(text) == {"hook": fingerprint("    generated;\n  ")}
    # and with a body that was never edited, a differently spaced marker is no edit
    spaced = text.replace(BEGIN, BEGIN[:-1] + " \n")
    assert section_fingerprints(spaced) == section_fingerprints(text)


def test_an_untouched_body_under_a_spaced_marker_still_follows(tmp_path):
    old = "class c;\n" + BEGIN + "    generated_v1;\n" + END + "endclass\n"
    new = old.replace("generated_v1", "generated_v2")
    dest = tmp_path / "f.svh"
    dest.write_text(old.replace(BEGIN, BEGIN[:-1] + " \n"), encoding="utf-8")
    result = merge(dest, new, generated_before=section_fingerprints(old))
    assert result.refreshed == ["hook"] and result.text == new


# ---------------------------------------------------------------------------
# The words are not
# ---------------------------------------------------------------------------

EXOTIC = {
    "a no-break space": "\u00a0",
    "an ideographic space": "\u3000",
    "a form feed": "\x0c",
    "a vertical tab": "\x0b",
    "a line separator": "\u2028",
    "a next-line": "\x85",
    "a unit separator": "\x1f",
}


@pytest.mark.parametrize("ch", EXOTIC.values(), ids=EXOTIC.keys())
def test_only_blanks_and_tabs_end_a_marker_line(tmp_path, ch):
    # `\s*$` on `str.splitlines()` lines took each of these for the end of a
    # marker line; the capture wants a blank, a tab or the newline. Validated,
    # not captured: the body was lost. They read like a marker now, and are not.
    for begin, end in ((BEGIN[:-1] + ch + "\n", END), (BEGIN, END[:-1] + ch + "\n")):
        dest = _file(tmp_path, begin, end)
        was = dest.read_bytes()
        with pytest.raises(MergeError, match="reads like a marker"):
            merge(dest, NEW)
        assert dest.read_bytes() == was


def test_a_carriage_return_is_part_of_the_line_end():
    # files are read with universal newlines; a caller that hands over CRLF text
    # gets the same sections, not a validated file without them
    text = ("class c;\n" + BEGIN + MINE + END + "endclass\n").replace("\n", "\r\n")
    assert validate_markers(text) == []
    assert extract_user_sections(text) == {"hook": MINE.replace("\n", "\r\n") + "  "}


NOT_MARKERS = {
    "Pragma": (BEGIN.replace("pragma", "Pragma"), END.replace("pragma", "Pragma")),
    "QUICKUVM": (BEGIN.replace("quickuvm", "QUICKUVM"), END),
    "a typo in pragma": (
        BEGIN.replace("pragma", "pragam"),
        END.replace("pragma", "pragam"),
    ),
    "a typo in quickuvm": (
        BEGIN.replace("quickuvm", "quikuvm"),
        END.replace("quickuvm", "quikuvm"),
    ),
    "quickuvm_custom": (
        BEGIN.replace("quickuvm custom", "quickuvm_custom"),
        END.replace("quickuvm custom", "quickuvm_custom"),
    ),
    "a commented-out pair": (BEGIN.replace("//", "// //"), END.replace("//", "// //")),
    "a typo in custom": (
        BEGIN.replace("custom", "custm"),
        END.replace("custom", "custm"),
    ),
    "custom left out": (BEGIN.replace("custom ", ""), END.replace("custom ", "")),
    "three slashes": (BEGIN.replace("//", "///"), END.replace("//", "///")),
    "text after begin": (BEGIN[:-1] + " // mine\n", END),
    "text after end": (BEGIN, END[:-1] + " of the hook\n"),
    "code before begin": (BEGIN.replace("  //", "  int x; //"), END),
    "begin misspelt": (BEGIN.replace("begin", "begn"), END),
    "no name": (BEGIN.replace(" hook", ""), END.replace(" hook", "")),
}


@pytest.mark.parametrize("begin, end", NOT_MARKERS.values(), ids=NOT_MARKERS.keys())
def test_a_line_that_reads_like_a_marker_and_is_not_one_is_refused(
    tmp_path, begin, end
):
    dest = _file(tmp_path, begin, end)
    was = dest.read_bytes()
    errors = validate_markers(dest.read_text(encoding="utf-8"))
    assert any("reads like a marker" in e for e in errors), errors
    with pytest.raises(MergeError, match="Malformed pragma markers"):
        merge(dest, NEW)
    with pytest.raises(MergeError):
        merge(dest, NEW, allow_drop=True)  # not an orphan: nothing lifts it
    assert dest.read_bytes() == was
    status = analyze(dest, NEW)
    assert status is not None and status.marker_errors


def test_a_marker_quoted_in_the_body_is_refused_not_cut_short(tmp_path):
    # the capture stopped at the quoted end marker: the code after it was dropped
    body = (
        MINE
        + "    // was: // pragma quickuvm custom hook end\n"
        + "    int after_the_quote;\n"
    )
    dest = _file(tmp_path, body=body)
    with pytest.raises(MergeError, match="line 4: reads like a marker"):
        merge(dest, NEW)


def test_the_error_names_the_line_and_says_what_a_marker_is(tmp_path):
    dest = _file(tmp_path, BEGIN.replace("pragma", "Pragma"), END)
    with pytest.raises(MergeError) as exc:
        merge(dest, NEW)
    msg = str(exc.value)
    assert "line 2: reads like a marker and is not one" in msg
    assert "'// Pragma quickuvm custom hook begin'" in msg
    assert "'// pragma quickuvm custom <name> begin'" in msg


def test_a_marker_quoted_in_a_string_is_refused_where_it_could_end_the_section(
    tmp_path,
):
    # the capture does not know a string from a comment: `end` followed by a
    # blank ends the section there, so the line is refused...
    cut = (
        MINE
        + '    $display("// pragma quickuvm custom hook end ok");\n    int after;\n'
    )
    with pytest.raises(MergeError, match="reads like a marker"):
        merge(_file(tmp_path, body=cut), NEW)
    # ...and `end` glued to the closing quote is no marker to anyone: kept whole
    whole = (
        MINE + '    $display("// pragma quickuvm custom hook end");\n    int after;\n'
    )
    assert whole in merge(_file(tmp_path, body=whole), NEW).text


@pytest.mark.parametrize(
    "line",
    [
        "    // see the docs on pragma quickuvm sections\n",
        "    // quickuvm pragma: none here\n",
        "    `pragma protect begin\n",
        "    // pragma translate_off\n",
        '    $display("pragma quickuvm custom hook begin");\n',
        "    /* pragma quickuvm custom hook begin */\n",
        # a first cut refused these three: text, not a marker the capture can take
        '    `uvm_info("DRV", "fill in // pragma quickuvm custom drive_item", UVM_LOW)\n',
        '    $display("step # pragma quickuvm check");\n',
        "    `define NOTE //pragma quickuvm\n",
        "    // the custom pragma for synthesis comes to an end\n",
        "    // custom hooks begin\n",
    ],
)
def test_text_that_only_mentions_the_words_is_a_body_like_any_other(tmp_path, line):
    dest = _file(tmp_path, body=MINE + line)
    assert validate_markers(dest.read_text(encoding="utf-8")) == []
    assert merge(dest, NEW).text == NEW.replace("begin\n", "begin\n" + MINE + line)
    assert MINE + line in merge(dest, NEW).text


# ---------------------------------------------------------------------------
# Through the generator
# ---------------------------------------------------------------------------

YAML = """
project: {name: one}
dut: {name: one, clock: clk, reset: rst_n}
reset: {external: true}
agents:
  - name: a
    interface: a_if
    sequence_item: a_item
    ports:
      inputs:  [{name: din, width: 8}]
      outputs: [{name: dout, width: 8, randomize: false}]
tests: [{name: smoke, num_items: 5}]
"""
B = "  // pragma quickuvm custom class_item_additional begin\n"


def _bench(tmp_path: Path):
    cfg = tmp_path / "one.yaml"
    cfg.write_text(YAML, encoding="utf-8")
    out = tmp_path / "tb"
    gen = Generator(ProjectConfig.from_yaml(cfg))
    gen.generate_all(out)
    return gen, out


def _edit_driver(out: Path, begin: str) -> Path:
    f = out / "a_driver.svh"
    text = f.read_text(encoding="utf-8")
    assert text.count(B) == 1
    f.write_text(text.replace(B, begin + MINE), encoding="utf-8")
    return f


@pytest.mark.parametrize(
    "begin",
    [B, B[:-1] + " \n", B[:-1] + "\t\n", B.replace("// ", "//")],
    ids=["as written", "a trailing blank", "a trailing tab", "no blank after //"],
)
def test_a_regeneration_keeps_the_code_under_a_spaced_marker(tmp_path, begin):
    # exit 0, `[~]`, and the user's line in a `.bak` only, for the two trailing
    # ones; the begin marker alone without its blank was refused (a stray `end`)
    gen, out = _bench(tmp_path)
    f = _edit_driver(out, begin)
    gen.generate_all(out)
    text = f.read_text(encoding="utf-8")
    assert B + MINE in text
    # and it is the file a well-spaced edit gives
    other = tmp_path / "other"
    other.mkdir()
    gen2, out2 = _bench(other)
    _edit_driver(out2, B)
    assert text == (out2 / "a_driver.svh").read_text(encoding="utf-8")


def test_a_regeneration_refuses_a_marker_written_wrong_and_writes_nothing(tmp_path):
    gen, out = _bench(tmp_path)
    f = out / "a_driver.svh"
    text = f.read_text(encoding="utf-8")
    f.write_text(
        text.replace(B, B.replace("pragma", "Pragma") + MINE).replace(
            "// pragma quickuvm custom class_item_additional end",
            "// Pragma quickuvm custom class_item_additional end",
        ),
        encoding="utf-8",
    )
    was = {p.name: p.read_bytes() for p in out.iterdir()}
    with pytest.raises(MergeError, match="a_driver.svh"):
        gen.generate_all(out)
    assert {p.name: p.read_bytes() for p in out.iterdir()} == was


def test_no_committed_example_has_a_line_that_reads_like_a_marker_and_is_not():
    # the rule is new: nothing the repository ships may trip on it
    root = Path(__file__).resolve().parents[1] / "examples"
    bad = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix not in {".sv", ".svh", ".f", ".c", ".h"}:
            if path.name != "Makefile":
                continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if "quickuvm" in text and validate_markers(text):
            bad.append(str(path.relative_to(root)))
    assert bad == []
