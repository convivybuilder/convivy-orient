// kb_doc_harness.mjs — drives editor_js/kb-doc.js over the vendored md-serial,
// on md-serial's own DOM stub, for tests/test_kb_editor_md_serial.py.
//
//   node kb_doc_harness.mjs corpus <dir>    one JSON line per .md file under dir
//   node kb_doc_harness.mjs format          one JSON object for the formatting run
//   node kb_doc_harness.mjs table           one JSON object for the table-cell edit run
//   node kb_doc_harness.mjs softbreak       one JSON object for the soft-line-break edit run
//   node kb_doc_harness.mjs pastespan       one JSON object for a pasted classless <span> run
//   node kb_doc_harness.mjs splitparagraph  one JSON object for the Enter-splits-a-paragraph run
//
// Paths are resolved from this file, so the test needs no install step.
import { readFileSync, readdirSync } from 'node:fs';
import { join, dirname, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const repo = join(here, '..', '..');
const { mountEditor } = await import(join(repo, 'vendor', 'md-serial', 'editor.js'));
const { makeDOMStub, selectRange } = await import(join(here, 'test-helpers.js'));
const kb = await import(join(repo, 'editor_js', 'kb-doc.js'));

function open(content) {
  const stub = makeDOMStub();
  const root = stub.createElement('div');
  const { frontmatter, body } = kb.splitFrontmatter(content);
  const ed = kb.mountBody(mountEditor, root, body, { document: stub });
  return { stub, root, frontmatter, ed };
}

function findDocs(dir) {
  const out = [];
  for (const e of readdirSync(dir, { withFileTypes: true })) {
    const p = join(dir, e.name);
    if (e.isDirectory()) out.push(...findDocs(p));
    else if (e.name.endsWith('.md') && e.name !== 'README.md') out.push(p);
  }
  return out.sort();
}

function corpus(dir) {
  for (const path of findDocs(dir)) {
    const content = readFileSync(path, 'utf8');
    const row = { path: relative(dir, path) };
    try {
      const { frontmatter, ed } = open(content);
      const checked = kb.checkedDraft(frontmatter, ed);
      row.split_lossless = frontmatter + kb.splitFrontmatter(content).body === content;
      row.has_frontmatter = frontmatter !== '';
      row.identical = kb.draft(frontmatter, ed) === content;
      row.checked_identical = checked.draft === content;
      row.round_trip_ok = checked.ok;
      row.failures = checked.failures.slice(0, 3);
    } catch (e) {
      row.error = String(e && e.message || e);
    }
    console.log(JSON.stringify(row));
  }
}

// Each command applied through kb-doc.js's COMMANDS table, the one the toolbar
// buttons dispatch through, with a selection set the way a reader's would be.
function format() {
  const fm = '---\nid: synthetic/format\nkind: reference\ntitle: Formatting\nstatus: current\n---\n\n';
  const content = fm + 'Heading here\n\nItem here\n\nBold and italic words\n\nLink text here\n';
  const { stub, root, frontmatter, ed } = open(content);
  // mountEditor renders the document into one wrapper element inside root.
  const blocks = () => Array.from(root.children[0].children);
  const text = (el) => Array.from(el.childNodes)[0];
  const sel = (el, a, b) => { const t = text(el); selectRange(stub, t, a, t, b); };
  const changed = {};
  const revisions = [ed.revision()];

  sel(blocks()[0], 0, 4); changed.heading = kb.COMMANDS.heading(ed); revisions.push(ed.revision());
  sel(blocks()[1], 0, 4); changed.bullets = kb.COMMANDS.bullets(ed); revisions.push(ed.revision());
  sel(blocks()[2], 0, 4); changed.bold = kb.COMMANDS.bold(ed); revisions.push(ed.revision());
  const p3 = blocks()[2];
  const after = Array.from(p3.childNodes)[1];
  selectRange(stub, after, 5, after, 11); changed.italic = kb.COMMANDS.italic(ed); revisions.push(ed.revision());
  sel(blocks()[3], 0, 9); changed.link = kb.COMMANDS.link(ed, 'https://example.com/x'); revisions.push(ed.revision());

  const checked = kb.checkedDraft(frontmatter, ed);
  console.log(JSON.stringify({
    original: content, frontmatter, draft: checked.draft, round_trip_ok: checked.ok,
    failures: checked.failures, changed, revisions,
  }));
}

// A cell typed into the way a reader would: md-serial gives each cell of a
// top-level table its own contenteditable island, so the text node changes and
// the browser fires `input` on the root.
function table() {
  const fm = '---\nid: synthetic/table\nkind: reference\ntitle: Table\nstatus: current\n---\n\n';
  const content = fm + 'Before\n\n|Name|Count|Note|\n|:---|:---:|---:|\n| alpha | 1 | `a\\|b` |\n|gamma|  2 |`c\\|d`|\n\nAfter\n';
  const { root, frontmatter, ed } = open(content);
  const tableEl = root.children[0].children[1];
  const th = tableEl.children[0].children[0].children[0];
  const td = tableEl.children[1].children[0].children[0];
  const revBefore = ed.revision();
  Array.from(td.childNodes)[0].data = 'beta';
  root.dispatchEvent({ type: 'input' });
  const checked = kb.checkedDraft(frontmatter, ed);
  console.log(JSON.stringify({
    original: content, frontmatter, draft: checked.draft, round_trip_ok: checked.ok,
    failures: checked.failures, tag: tableEl.tagName,
    th_editable: th.getAttribute('contenteditable'), td_editable: td.getAttribute('contenteditable'),
    revision_advanced: ed.revision() > revBefore,
  }));
}

// A paragraph of three lines joined by soft breaks (no blank line between
// them — the shape a CommonMark paragraph continuation takes), edited by
// changing one word in the middle line, the way a reader's own edit would:
// the text node changes and the browser fires `input` on the root. The
// paragraph after it is left untouched, so its own soft break takes the
// verbatim source-slice path and is the control this run doesn't need to
// fix anything to pass.
function softbreak() {
  const fm = '---\nid: synthetic/softbreak\nkind: reference\ntitle: Softbreak\nstatus: current\n---\n\n';
  const content = fm
    + '{{#discount}}\n'
    + 'Save 20% at checkout\n'
    + '{{/discount}}\n\n'
    + 'Kindly,\n'
    + 'The hosts\n';
  const { root, frontmatter, ed } = open(content);
  const blocks = () => Array.from(root.children[0].children);
  const edited = blocks()[0];
  const target = Array.from(edited.childNodes).find(n => n.nodeType === 3 && n.data.includes('20%'));
  target.data = target.data.replace('20%', '30%');
  root.dispatchEvent({ type: 'input' });
  const checked = kb.checkedDraft(frontmatter, ed);
  console.log(JSON.stringify({
    original: content, frontmatter, draft: checked.draft, round_trip_ok: checked.ok,
    failures: checked.failures,
  }));
}

// A paragraph split into two, the DOM shape a browser leaves behind after a
// reader presses Enter mid-paragraph (md-serial has no Enter key handling of
// its own — the browser splits the block natively, and save() detects the
// split the same way it detects any other content change: the first <p>'s
// structural signature no longer matches what was recorded at mount).
function splitparagraph() {
  const fm = '---\nid: synthetic/split\nkind: reference\ntitle: Split\nstatus: current\n---\n\n';
  const content = fm + 'Hello world\n\nSecond paragraph\n';
  const { stub, root, frontmatter, ed } = open(content);
  const docRoot = root.children[0];
  const first = Array.from(docRoot.children)[0];
  const textNode = Array.from(first.childNodes)[0];
  const full = textNode.data;
  const splitAt = full.indexOf(' ');
  textNode.data = full.slice(0, splitAt);
  const newP = stub.createElement('p');
  newP.appendChild(stub.createTextNode(full.slice(splitAt + 1)));
  const second = Array.from(docRoot.children)[1] ?? null;
  docRoot.insertBefore(newP, second);
  root.dispatchEvent({ type: 'input' });
  const checked = kb.checkedDraft(frontmatter, ed);
  console.log(JSON.stringify({
    frontmatter, draft: checked.draft, round_trip_ok: checked.ok, failures: checked.failures,
  }));
}

// A paste from email, Google Docs or a web page: the browser wraps styled
// text in a classless <span style="..."> inside the paragraph it lands in.
// The paragraph also holds a soft break, so the run shows the paste saving
// as plain text while that paragraph's line break survives (issue
// 01M7VHEZPFXCPAFEQXY7RT89EH). Ported from knowledge #1415's upstream test.
function pastespan() {
  const fm = '---\nid: synthetic/pastespan\nkind: reference\ntitle: Paste\nstatus: current\n---\n\n';
  const content = fm + 'Hello world.\nSecond line\n';
  const { stub, root, frontmatter, ed } = open(content);
  const p = root.children[0].children[0];
  const textNode = Array.from(p.childNodes).find(n => n.nodeType === 3 && n.data.includes('Hello'));
  textNode.data = 'Hello ';
  const span = stub.createElement('span');
  span.setAttribute('style', 'color: red');
  span.appendChild(stub.createTextNode('world'));
  const rest = stub.createTextNode('.');
  // The stub has no nextSibling, so the node after the edited text is found
  // by its index in childNodes.
  const after = Array.from(p.childNodes)[Array.from(p.childNodes).indexOf(textNode) + 1] ?? null;
  p.insertBefore(span, after);
  p.insertBefore(rest, after);
  root.dispatchEvent({ type: 'input' });
  let checked;
  try {
    checked = kb.checkedDraft(frontmatter, ed);
  } catch (e) {
    console.log(JSON.stringify({ error: String(e && e.message || e) }));
    return;
  }
  console.log(JSON.stringify({
    frontmatter, draft: checked.draft, round_trip_ok: checked.ok, failures: checked.failures,
  }));
}

const [mode, arg] = process.argv.slice(2);
if (mode === 'corpus') corpus(arg);
else if (mode === 'format') format();
else if (mode === 'table') table();
else if (mode === 'softbreak') softbreak();
else if (mode === 'splitparagraph') splitparagraph();
else if (mode === 'pastespan') pastespan();
else { console.error('usage: kb_doc_harness.mjs corpus <dir> | format | table | softbreak | splitparagraph | pastespan'); process.exit(2); }
