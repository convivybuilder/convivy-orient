# Vendored: md-serial

`md-serial.js`, `render.js` and `editor.js` are byte-for-byte copies of
`scripts/md-serial/` in the `convivy/knowledge` repository, at commit
`a2dfdd200fbf7ba2667a65e27e71f220b44ad107` (md-serial's own last change there is
`ff373c3d`, merged by knowledge#895). md-serial is MIT-licensed and has no dependencies.

Orient holds no clone of that repository, so the knowledge-base editor
(`kb_editor.py`) loads these copies from `/editor/js/<name>`, a full-tier route in
`server.py`. `tests/md_serial_stub/test-helpers.js` is md-serial's own DOM stub
from the same commit, used only by the tests.

Do not edit these files here. To take a newer md-serial, copy the three files
and the stub from a newer knowledge commit, update the commit above, and run
`tests/test_kb_editor_md_serial.py`, which runs the round-trip corpus over them.

## Orient-local divergence from upstream

`render.js`'s `softbreak` case and `editor.js`'s `inlineToMarkdown` `br` case
diverge from the commit above (issue_01M7VHEZPFXCPAFEQXY7RT89EH): upstream
renders a soft line break as a literal space, which a changed paragraph's
regenerated Markdown then saves as one joined line, losing every line break
an untouched paragraph would have kept. Here, `render.js` renders a soft
break as `<br class="md-softbreak">` instead of a space, and `editor.js`
writes that element back as `\n` (a table cell still collapses it to a
space, as it does a hard break, since a table row is one physical line).
Carry this divergence forward when taking a newer md-serial commit, until
upstream fixes the same bug.

## Ported from upstream after the commit above

`editor.js`'s `inlineToMarkdown` `span` case carries knowledge #1415's hunk
(merged at `0bdd8c9d`): a classless `<span>`, which a browser's paste from
email, Google Docs or a web page wraps around styled text, saves as its
children's Markdown with the style dropped, rather than failing with
`unrecognised span class ""`. Only that hunk was taken. Copying knowledge's
whole `editor.js` would undo the soft-break divergence above.
