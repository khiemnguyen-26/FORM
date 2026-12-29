# AutoFormCLI

Fill in web forms from a spreadsheet, one row at a time.

AutoFormCLI scans a form, matches its questions to the columns in your CSV, Excel, or JSON file, and submits one response per row. It saves its progress as it goes, so you can stop a run and pick it up later. Use the local web dashboard or the command line; both run on your own machine.

**[Hướng dẫn đầy đủ bằng tiếng Việt](README.vi.md)**

> [!IMPORTANT]
> Only use this on forms you own or have permission to submit to. Bulk submissions to someone else's form may break its terms of service or the law. AutoFormCLI does not solve CAPTCHAs.

## Features

- **Form scanning:** reads standard HTML fields, ARIA widgets, and Google Forms, including forms inside iframes.
- **Column matching:** pairs questions with columns using fuzzy matching and Vietnamese–English synonyms. You can correct any match by hand.
- **Data checks:** flags missing required values, malformed emails, and answers that don't match the form's options.
- **Dry runs:** fills in the whole form and takes a screenshot without submitting it.
- **Pacing:** waits a fixed or random time between rows, and can keep to set hours of the day.
- **Resume:** tracks each row and skips the ones already submitted.

## Installation

You need Python 3.10 or later.

```bash
git clone https://github.com/khiemnguyen-26/FORM.git
cd FORM
pip install -r requirements.txt -r requirements_web.txt
python -m playwright install chromium
```

## Quick start

### Web dashboard

```bash
python web_app.py
```

On Windows, you can double-click `mo_dashboard.bat` instead. The dashboard opens at <http://127.0.0.1:8000> and walks you through four steps:

1. Scan a form and upload your data.
2. Match columns to questions and fix any flagged cells.
3. Choose the timing, do a dry run, then start the real one.
4. Watch progress, review screenshots, and retry failed rows.

The dashboard and command-line messages are in Vietnamese.

To use another port, set `AUTOFORM_PORT`. Set `AUTOFORM_NO_BROWSER=1` to stop the browser from opening automatically.

### Command line

```bash
# 1. Scan the form
python main.py scan --url "https://docs.google.com/forms/d/e/<FORM_ID>/viewform" --out schemas/survey.json

# 2. Match your columns to its questions
python main.py map --schema schemas/survey.json --data data/survey.csv

# 3. Test one row without submitting
python main.py run --schema schemas/survey.json --data data/survey.csv --dry-run --limit 1

# 4. Submit for real
python main.py run --schema schemas/survey.json --data data/survey.csv --state state/survey.json
```

For Google Forms, use the `/viewform` link that respondents see, not the `/edit` link.

After the dry run, check the image in `screenshots/` before you submit anything. After the real run, compare the results with the form's own responses.

### Try it on the sample form

The repo includes a local form, so you can try the tool without touching a live one. Replace the path with the location of your copy:

```bash
python main.py scan --url "file:///C:/path/to/FORM/samples/live_form.html" --out schemas/demo.json
python main.py map --schema schemas/demo.json --data samples/live.csv --yes
python main.py run --schema schemas/demo.json --data samples/live.csv --dry-run --limit 1 --headless
```

## Preparing your data

Put column names in the first row and one response in each row after that. Names close to the question text match best.

| Question type | What to enter | Example |
|---|---|---|
| Text, email, phone | The value as it should appear | `an@example.com` |
| Radio, dropdown | The text of one option | `Marketing` |
| Checkboxes | Options separated by `;` | `Python;Docker` |
| Single checkbox | `yes`, `true`, `1`, `x`, or `có` to tick it | `yes` |
| Rating scale | A number | `5` |
| Date | `YYYY-MM-DD` or `DD/MM/YYYY` | `2026-01-15` |
| File upload | The path to an existing file | `D:\files\cv.pdf` |

## Common options

These work with `python main.py run`. Add `--help` to any command for the full list.

| Option | Default | What it does |
|---|---|---|
| `--delay-min`, `--delay-max` | `45`, `180` | Range for the random wait between rows, in seconds |
| `--mode fixed --delay 60` | off | Waits the same time between all rows |
| `--window 08:00-22:00` | none | Only starts rows between these hours |
| `--limit 50` | none | Stops after this many rows |
| `--start-row 10` | `1` | Starts from this data row |
| `--headless` | off | Hides the browser window |
| `--dry-run` | off | Fills in the form without submitting |
| `--state state/survey.json` | `state/state.json` | Where progress is saved; use one file per form |
| `--retry-failed` | off | Includes rows that failed earlier |
| `--reset` | off | Clears saved progress, so finished rows are **submitted again** |

## Stopping, resuming, and retries

Press `Ctrl+C` to stop, then run the same command again to continue. If you edit a row after it has run, it counts as a new row.

Network errors and timeouts are retried only if they happen before the Submit button is clicked. If the click went through but no confirmation appeared, the row is marked as failed and left alone to avoid a duplicate. Check the form's responses before using `--retry-failed`.

## Privacy

The contents of `data/`, `schemas/`, `state/`, and `screenshots/` stay out of Git because they can hold personal data or form links.

Matching runs locally by default. The optional `--llm` flag for `map` asks Claude to help with unmatched questions; it needs the `anthropic` package and an `ANTHROPIC_API_KEY`.

## Limitations

- Forms that require signing in are not supported from the command line.
- The text box attached to an "Other" option is not filled in.
- Fields inside a shadow DOM are not detected.
- `scan` only sees the first page of a multi-page form. Later pages are matched during the run, so clear column names matter.
- Typeform and Microsoft Forms are untested.
- The browser setup hides some basic signs of automation, but sites may still block it.

So far, the tool has been tested on the sample forms and on a three-page Google Form with 12 rows.

## Project layout

| Path | Purpose |
|---|---|
| `main.py` | Command-line entry point |
| `web_app.py`, `web/` | Dashboard server and interface |
| `scanner.py` | Finds fields and navigation buttons |
| `mapper.py` | Loads data, matches columns, checks values |
| `filler.py` | Fills in pages and confirms submission |
| `scheduler.py` | Handles timing, retries, and saved progress |
| `models.py` | Schema data models |
| `stealth.py` | Browser setup |
| `status.py` | Prints saved progress for a form |
| `samples/` | Local forms and data for testing |

## License

[MIT](LICENSE)
