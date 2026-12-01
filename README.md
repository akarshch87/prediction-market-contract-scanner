# Kalshi Contract Scanner

The scanner reads public Kalshi market metadata and saves contracts that need a closer look in SQLite. It checks for missing titles or rules, placeholder text, conflicting dates or thresholds, and identical conditions for Yes and No. Each finding includes the fields or rule text that triggered the check.

## Run the example

Use Python 3.12 or later. From the project directory, open PowerShell and run:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
kalshi-scan scan --fixture tests/fixtures/contracts.json
kalshi-scan queue
kalshi-scan review --ticker BAD-DATE --outcome candidate --note "Check the expiry date in the rules"
kalshi-scan history --ticker BAD-DATE
```

The fixture runs without network access. Review decisions stay in the local database. If the contract changes, the scanner checks it again and either reopens the finding or marks it resolved.

## Scan public markets

Run `kalshi-scan scan` to query the public API. Use `--min-updated-ts` with a Unix timestamp to limit the scan to recent metadata updates. Changes to quotes or volume update the stored snapshot without rerunning the contract checks.

Each API page is checked before its markets are saved. Temporary failures are retried up to three total attempts. If a later page fails, earlier results stay in SQLite and can be reused on the next run. Findings are candidates for human review. The scanner reads market data and writes only to its local database.

## Test the checks

```powershell
python -m pytest
python -m kalshi_scanner.synthetic_study --seed 20261118 --each 100
```

The study measures precision and recall on fictional contracts. The validation notes show which cases were flagged and which were missed. [Validation](docs/VALIDATION.md) · [Configuration](docs/CONFIGURATION.md) · [Methodology](docs/METHODOLOGY.md)
