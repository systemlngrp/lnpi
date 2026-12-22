# Audit Tally

Fetches vouchers from Tally and saves them to the LNPI database, where the Audit Dashboard compares them with the app's records.

| Voucher type | Fetch from |
| --- | --- |
| Manufacturing Journal | 2026-06-01 |
| Purchase | 2026-06-05 |
| Consumption Journal | 2026-06-06 |
| Debit Note | 2026-06-06 |
| Sales | 2026-06-17 |

Every type is fetched up to today.

## Set up (once, on the PC where Tally runs)

1. Install Python 3.10 or newer.
2. Put your settings file in this folder, named `.env` or `tally_audit_dashboard_helper.env`. To make a new one, copy `tally_audit_dashboard_helper.env.example` to `.env` and fill in the database lines.
3. Open Tally with the correct company and XML/HTTP enabled on port 9004 (or change `LNPI_AUDIT_TALLY_PORTS`).
4. In this folder, run `python -m pip install -r requirements.txt`.

## Run

Open `audit_tally.py` in VS Code and press Run, double-click `run_audit.bat`, or:

```powershell
python audit_tally.py
```

It prints the voucher count and amount for each type and whether they were saved. To use other dates for all types:

```powershell
python audit_tally.py --date-from 2026-07-01 --date-to 2026-07-31
```

The dashboard totals show the most recent run, so run again without dates afterwards.

Each run replaces the vouchers already saved for the same type and dates, so it is safe to repeat. Vouchers saved earlier for dates before the start date are left as they are.

## Change a start date

Edit `LNPI_AUDIT_DEFAULT_START_DATE_<TYPE>` in the env file, for example `LNPI_AUDIT_DEFAULT_START_DATE_SALES=2026-07-01`. Without it, the date in `VOUCHER_START_DATES` in `audit_tally.py` is used.

## Server mode

`python audit_tally.py --server` listens on `http://127.0.0.1:8765` with the same addresses as `python/tally_audit_dashboard_helper_9004.py`. Dates are optional and default to the table above.

Logs: `tally_audit_dashboard_helper.log` and `voucher_amount_log.log`, in this folder.
