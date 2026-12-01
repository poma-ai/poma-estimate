# poma-estimate

Point it at a folder to get the two result lines, counts per file type, and a
small result file to send to POMA. This tool itself opens no network connection
and skips files that exist only in the cloud. Nothing is sent automatically.
Your operating system may use the network for network folders or cloud-synced
result locations.

## Run it from source

Needs [uv](https://docs.astral.sh/uv/) (installs Python itself):

```
git clone https://github.com/poma-ai/poma-estimate.git
cd poma-estimate
uv run poma-estimate /path/to/a/folder
```

The first run downloads the dependencies (about a minute). `uv run pytest` runs the tests.

## Install and run (3 steps, no admin rights)

These one-line installers download the released binaries.

**macOS / Linux**

1. Open the *Terminal* app.
2. Paste this line and press Enter:

   ```
   curl -fsSL https://raw.githubusercontent.com/poma-ai/poma-estimate/main/install.sh | sh
   ```
3. When asked, drag the folder you want to check into the Terminal window and press Enter.

**Windows**

1. Open *PowerShell*.
2. Paste this line and press Enter:

   ```
   irm https://raw.githubusercontent.com/poma-ai/poma-estimate/main/install.ps1 | iex
   ```
3. When asked, paste the folder path and press Enter.

The installer downloads one program (about 40 MB) into your user folder
(`~/.poma-estimate`, or `%LOCALAPPDATA%\poma-estimate` on Windows), checks its
checksum and starts it. To run it again later:
`~/.poma-estimate/poma-estimate <folder>`. Nothing is installed system-wide and
nothing leaves your computer.

## Usage

```
poma-estimate [path]
```

If the path is omitted, the tool asks for a folder. Subfolders are always included.

Before scanning, a short banner on stderr explains that the tool opens no
network connections: you can switch off your internet connection while it runs.
It reads document contents to count them. During the walk, it also checks the
content marker of files named `poma-estimate-result-*.json` that are at most
64 KiB; it opens no other files for result detection. The banner says the result file is normally
on your Desktop and explains what to send to POMA; the exact location is printed
after saving. Network folders can require the operating system to open network
connections, and cloud software may sync a saved result file. To avoid that,
select local folders and keep the Desktop local, or switch off the internet.
Progress goes to stderr; results go to stdout (illustrative first lines):

```
     0.1s  walked, size-based guess                     ~2,400 units (rough guess)
     2.6s  all files measured                           ~1,800 units
----- copy from here -----
Estimated PrimeCut pages billed at current rates (not guaranteed): 1,200
Estimated index4.ai distribution/difficulty index (submit this for custom pricing): 120 files, 85.0 MB; Text PDF 50%/.33, Scanned PDF 30%/.55, Office 20%/.18
----- to here -----
```

### What the two lines mean

The first two result lines keep the wording below. Counts per file type follow.
At the end, the tool prints the saved file's location and asks you to send it, or copy the
text between `----- copy from here -----` and `----- to here -----`, to POMA.
That block and the saved result file contain no file names or paths.
After the closing marker, the screen lists up to 20 unreadable files with their
relative paths and reasons, followed by "and N more" if needed. These details
are for your own use and are not saved in the result file. The saved location
also appears after the closing marker. Send the result file or the copy block.
Nothing is sent automatically.

Each scan saves `poma-estimate-result-YYYYMMDD-HHMMSS.json`, normally on your Desktop,
including a redirected Windows Desktop or a Linux XDG Desktop. If that folder
is missing or cannot be written, it tries your home folder, then the current
folder, preferring locations outside the scanned folder (including symlink
aliases). If those cannot be used, it tries the defaults inside the scan, starting
with Desktop. Scanning your home folder from your home folder therefore still
runs and saves a result. The walk checks only names matching the case-sensitive
pattern `poma-estimate-result-*.json`, with a size at most 64 KiB. It skips those
that contain valid JSON objects with `"poma_estimate_result": true`,
or the earlier 0.4.0 shape containing `format_version`, `tool_version`,
`result_lines` and `scan_code`. The end summary reports how many were skipped.
Other documents, including similarly named files, are counted as before.
Renamed results outside this pattern are counted as
ordinary input when they have a supported extension; keep them outside the scan.
An explicitly selected single local file is always counted.
The location is reported only after a successful save: Desktop,
home folder, current folder, or a path with `~` where possible (`~` means your
home folder, including on Windows; it is a display shorthand).
Existing files are never replaced; numbered suffixes distinguish repeated runs.
The result is written after scanning. If none of the save locations can be
written, the tool reports the failure and the printed copy block can still be
sent to POMA.

The small file contains an explicit result marker, format version, tool version, creation time, the two
result lines, completion and stop status, and one opaque `PE1.` scan code.
It contains no file names, paths, folder names, user or host names, or file
contents. The code contains aggregate counts, including images, media minutes, archives and sampling
coverage, plus coarse page and text-density distributions for measured files.
It is encoded, not encrypted.

**Line 1: PrimeCut.** An estimate of the PrimeCut pages at current rates. It is
not guaranteed; **the invoice is what counts**. On a very large folder the tool
measures a sample within its 600-second time limit and extrapolates both
lines from it.

PDFs use the detailed unit calculation: page count, pages with under 200
characters of text after collapsing repeated whitespace, extracted text tokens,
and significant image placements. Layout padding does not suppress the OCR
allowance, and extracted text token counts are unchanged by this normalization.
Text-only, scanned and mixed PDFs use the same calculation, including estimated
OCR text only for pages counted as scanned, plus description tokens for images.
PDF text uses the bundled pdfminer parser on every operating system, so installed
PDF command-line tools do not change the estimate. Extraction can take longer on
systems that previously used an installed `pdftotext` command.
The expected token count is extracted text tokens + scanned pages x 850 +
significant image placements x 80; units are the larger of the page count and
the token count rounded up to 1,000-token blocks. When these inputs are
available, the final estimate uses those units directly. The difficulty index
on line 2 still describes the document mix.
If an input is unavailable, the estimate falls back to difficulty-weighted
units from the available counts. If image placements cannot be read, including
unsupported path or text clipping and images painted with tiling patterns,
embedded image references from page, nested form and tiling pattern resources
supply the description-token estimate when available;
otherwise image-description tokens are omitted. Unreadable PDFs use a size
estimate.
If text extraction fails, the estimate uses an OCR token allowance for every
page. The unavailable text and scanned-page counts are omitted from that file's
measured counts and text-density statistics. Aggregate counts sum only the
available measurements.
Markdown and plain text use their token counts and document difficulty weight.

**Line 2: index4.ai.** For a custom index4.ai quote, send both lines (or the
scan code). It starts
with the files and total size you would upload. An archive counts as the
supported files inside it (their unpacked size), because POMA does not unpack
archives; an archive that cannot be listed (or one nested in another) counts as
one file of its own size, and the files and size then start with "~" (the same
mark appears when the run did not cover everything: a folder that could not be
read, archives not yet measured, files that vanished during the scan). After
the semicolon come up to seven kinds of content, largest first: `Text PDF`
(PDFs with a text layer and converted documents such as EPUB), `Scanned PDF`
(PDFs where 80% or more of the pages have no text), `Office` (Word and
spreadsheets), `Presentations`, `Text` (Markdown, web pages, plain text and
data, XML), `Images` (images and any other supported file) and `Audio & video`.
Files inside archives count in their own kind. Each kind shows `share/index`:

- the share is that kind's share of the page count. Shares of 1% or more are
  whole percents; a smaller share keeps one decimal (`0.4%`), and `<0.1%` means
  less than a tenth of a percent, so a small kind is never dropped. The shown
  shares can therefore add up to a little more than 100%;
- the index is the difficulty index of that kind, from 0 to 1 (higher means
  more processing per page), averaged over its files weighted by their pages,
  with two decimals: `.33`, `1`.

Kinds with no pages are left out. For a sampled run both come from the same
extrapolated totals as the page count.

The stage lines on stderr count `units`, which are the PrimeCut pages: per file,
the largest of its pages, its started minutes of audio or video, its 1,000-token
blocks of delivered text, and 1, summed over the files. An archive counts as the files inside it that POMA would read once
unpacked, so an archive with no readable files inside counts 0. All figures
are estimates, not a quote.

Plain counts per file type follow the two lines; you can check
them against your own files, for example:

```
PDF: 93 files, 312.4 MB, 1,629 pages, 591 pages with under 200 characters of text, 905,104 text tokens, 940 images
Presentations (PPTX, PPT, ODP, Key): 4 files, 20.4 MB, 32 slides, 27 slides with visual content, 27 images
Markdown: 9 files, 138.0 KB, 35,928 text tokens, 14 images
```

"Images" are the ones that get described (in PDFs, visible at 5 % of the page or
more after clipping; elsewhere at least 100 x 100 px and 5 KB). PDF image counts
apply page bounds, form bounds and convex polygon clips, including rectangles.
Curved, compound or self-intersecting clipping paths and text clipping (rendering
modes 4 to 7) use the reported missing-input fallback when they affect image placements.
Images painted with tiling patterns also use this fallback: embedded image
references are counted, while the number and visible area of repeated tiles
are unavailable. Selecting a pattern without painting it does not change the
image count or trigger a fallback.
Archives (`.zip`, `.tar`, …)
are counted by what they contain (zip listings are read, never extracted;
other archives by their size), and POMA does not unpack archives, so unpack
them before upload.

1. Walk the tree (hidden files skipped, symlinks not followed) and make a
   quick guess from file counts and sizes.
2. Measure growing random samples (stratified by file type and size) and
   extrapolate, with a 95% error bar.
3. Stop when every file has been measured or when 600 seconds
   are used up, whichever comes first. Pressing Ctrl-C stops
   early and prints the best estimate so far, the count details and a clear
   early-stop notice, and saves the result file.
   During the folder walk no contents have been measured: the saved estimate
   uses only the sizes discovered so far and marks the walk incomplete.
   During measuring it keeps completed measurements and estimates the rest
   from samples or sizes. An interrupted scan that saves successfully exits
   with status 0; a save failure exits 1. Invalid input exits 2. Ctrl-C before
   scanning or during final output
   exits 130 and may leave no result file. Every progress line forecasts
   the error bar at the time limit and how long measuring every file would
   take (from the time each file type took so far), so you can decide to
   wait or stop. Small folders are measured
   completely. While sampling, the error bar assumes no extreme outlier
   files among the unmeasured ones; very large text files and audio/video
   without duration headers are always estimated, never read in full.

On Windows, only the offline and recall attributes decide whether content is
stored online only: `FILE_ATTRIBUTE_OFFLINE` (`0x1000`),
`FILE_ATTRIBUTE_RECALL_ON_OPEN` (`0x40000`), and
`FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS` (`0x400000`). These are checked before
reading files, regardless of provider. A hydrated placeholder
keeps its `IO_REPARSE_TAG_CLOUD_*` tag; the tag alone never causes a skip.
`FILE_ATTRIBUTE_PINNED` (`0x80000`) and `FILE_ATTRIBUTE_UNPINNED` (`0x100000`)
express intent, not current availability. Pinned or locally available files
without offline/recall attributes are read normally. A directory is not listed
only when it has `RECALL_ON_OPEN` or `OFFLINE`. A directory with only
`RECALL_ON_DATA_ACCESS` is partly virtualised: it is walked normally and each
child is checked separately. Microsoft documents that enumerating such a
directory can fetch directory content from remote storage.
Online-only files are skipped and not counted. After the copy block, the tool
reports their count and total size and asks you to make them available offline.
The result file's scan code includes that count (`icloud_skipped`, retained for
compatibility) and size (`cloud_skipped_bytes`), without names or paths.
Online-only folders are not listed,
and their unknown contents make the count incomplete. On macOS, the dataless
flag is checked. This Windows behaviour is verified by simulation only and
has not been run on Windows.

Sources: Microsoft's [file attribute constants](https://learn.microsoft.com/en-us/windows/win32/fileio/file-attribute-constants),
[CfHydratePlaceholder](https://learn.microsoft.com/en-us/windows/win32/api/cfapi/nf-cfapi-cfhydrateplaceholder)
(fills the placeholder), and [CfRevertPlaceholder](https://learn.microsoft.com/en-us/windows/win32/api/cfapi/nf-cfapi-cfrevertplaceholder)
(removes its reparse tag when reverting to a regular file).

On Linux, Python's `os.stat` exposes no
portable equivalent for cloud/offline files. Network and provider-backed mounts
remain the user's choice; the operating system can access them over the network.
Sparse files alone are not treated as online-only files.

Terminal output visibly escapes control characters in names and characters that
the terminal's encoding cannot represent.

Benchmark: a folder with 165k supported files (17 GB) took 8.5 min
measured completely; the estimate was within 3% after 3 min.

## What it measures

Covers the formats POMA ingests. Aliases route to the
same parser (e.g. `htm`/`xhtml`/`shtml`/`mhtml`/`aspx` all use the
HTML/markdownify path; `yml` uses the YAML path; `jpe` uses the JPEG path).

| Family | Extensions | Pages | Tokens |
|---|---|---|---|
| PDF | `pdf` | `pypdf` page count, with oversized-page presplit emulated (height >1000pt → split into 2000pt chunks) | extracted text → o200k_base tokenizer + estimated OCR text for scanned pages + per-significant-image description band |
| Office OOXML | `docx`, `dotx`, `pptx`, `potx`, `ppsx`, `xlsx`, `xltx` | DOCX: the larger of Word's stored page count / page breaks and characters ÷ 2,500. PPTX: slide count (zip+xml fallback handles slideshow/template variants python-pptx rejects). XLSX: 1. | text + per-image band |
| Legacy Excel | `xls` (xlrd), `xlsb` (pyxlsb) | 1 | all cells across all sheets |
| Legacy Word | `doc` (olefile) | char-heuristic | naive OLE `WordDocument` stream extraction |
| OpenDocument | `odt`, `ods`, `odp` | text doc paginated, presentation = slide count, spreadsheet = 1 | text + embedded image band |
| HTML | `html`, `htm`, `xhtml`, `shtml`, `mhtml`, `aspx` | 1 | BeautifulSoup → markdownify + per-`<img>` band |
| Plain text / markdown | `txt`, `log`, `text`, `md`, `markdown`, `mdown`, `mkd`, `mkdn` | 1 | tokenized raw text |
| Structured data | `xml`, `xsd`, `xsl`, `xslt`, `rss`, `atom`, `kml`, `opml`, `gpx`, `tcx`, `json`, `json5`, `geojson`, `yaml`, `yml`, `toml`, `ini`, `cfg`, `conf`, `env` | 1 | tokenized text (XML-family gets markup-stripped) |
| SPICE netlist | `cir`, `sp`, `spice`, `ckt` | 1 | tokenized text |
| Tabular | `csv`, `tsv`, `tab` | 1 | tokenized raw text |
| EPUB | `epub` | rendered pages: reading-spine text length, one page per spine document at least, plus explicit page breaks (approximate) | spine text + image band |
| RTF | `rtf` | 1 | stripped text |
| Audio / video | `mp3`, `wav`, `m4a`, `aac`, `flac`, `ogg`, `opus`, `mp4`, `mov`, `mkv`, `avi`, `webm`, … | one unit per started minute | duration from the file header where possible (MP4/MOV/M4A, WAV, MP3), else estimated from file size with a wide band |
| Image-as-document | `png`, `jpg`, `jpeg`, `jpe`, `gif`, `bmp`, `heic`, `heif`, `svg`, `ico`, `tiff`, `tif`, `webp`, `psd`, `ai`, `eps` | 1 (multi-page TIFF: one per frame) | image-as-document detailed-description band (tiny <100px or <5KB images collapse to icon band) |

## Band semantics & calibration

When the unit count for a file can be predicted exactly (a PDF with
extractable text and no embedded images, a plain text file), the band
collapses to a single number. When vision is in play, the estimate
uses a low/expected/high range from real description-token
measurements; the printed total is the rounded expected value.

**Calibrated 2026-05-19** against 72 image descriptions across 21
real `.poma` archives:

| Percentile | Embedded image description tokens |
|---|---|
| p50 | 48 |
| p75 | 161 |
| p90 | 245 |
| p95 | 264 |
| p99 | 296 |
| max | 342 |

Aggregate measurement: image-description tokens are **0.9% of total tokens**
on average. Page count dominates the unit math in 20 of 21 sampled
archives; tokens dominate only on text-dense single-image documents and
very long Georgian/CJK text where tokenization is
inefficient.

Validated against ground truth in 3 paired processing archives where the
source PDF was available locally: estimator's "expected" band hits the
true unit count exactly (114→114, 98→98, 252→252).

## Build (developers)

Requires `uv` (Python 3.11+):

```bash
uv sync --group dev
./build.sh    # produces dist/poma-estimate-<platform>
```

Windows builds use `.github/workflows/build.yml`.

## Known limits

- Verified locally on macOS with Python 3.12. Windows cloud attributes,
  redirected Desktop registry lookup and legacy console encoding are covered
  by simulated tests, without a real Windows or OneDrive run. CPython's
  `Path.stat` on cloud reparse points has not been checked on Windows.
  Linux XDG Desktop parsing is unit-tested, without a Linux run.
  Python 3.11 and the frozen binaries have not been exercised locally; the
  build smoke test does not check redirected Desktop saving.
- The scan notice appears before scanning, after the installer's folder prompt.
  The installer itself downloads the executable and its checksum list.
- Cloud state can change between the final metadata check and opening a file.
  Detected online-only files are skipped; no portable check can make the
  metadata check and open atomic.
- Network folders are read by the operating system over the network.
- Estimates are not guarantees.
- A Linux account without a resolvable home directory is not supported by the
  default save-location lookup.
- Scanned PDFs assume ~850 tokens/page (no local OCR). Real OCR'd text
  may push the per-page unit count higher on text-dense scans.
- Image-description bands for **image-as-document** inputs are
  extrapolated, not measured; the calibration corpus is all PDFs.
- `.doc` (Word 97 and later) text is read from the document's piece table;
  token counts match LibreOffice's text export within ~1–3% on the files
  tested, page counts are estimated from text length. Older Word 6/95 files
  fall back to a rough scan and are marked approximate; encrypted ones are
  counted by size.
- Not yet supported (would need heavyweight dependencies for little
  accuracy gain): `ppt`, `pps`, `pub` (legacy MS Office binary), `pages` /
  `numbers` / `key` (iWork), `vsd` / `vsdx` (Visio), `dwg` / `dxf` (CAD),
  `djvu`, `mobi`, `xps` / `oxps`, `ps`. They are not counted.
- Audio or video embedded in a document (a clip in a slide deck, for
  example) is counted by PrimeCut as started minutes on top of the
  document's pages. The tool does not count those minutes yet, so such
  documents come out low.
- The tool does not connect to the POMA API; the result is an estimate.
