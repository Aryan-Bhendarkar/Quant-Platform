# What nseindia.com serves an honestly-identified client (2026-12-12)

Evidence for ADR 0017. Three requests in all, each with `User-Agent:
qp-data/1.0 (personal research; low rate)`, 16–20 s apart, plain `urllib`, no cookies, no
`Referer`, no browser.

The question this answers: ADR 0017 only pays for itself if NSE actually serves a client that
identifies itself honestly. If it had refused and needed a browser-shaped request to get in,
clause 5 of the ADR would have turned every NSE download back into an owner download, and P0-16
would still be blocked. It did not refuse.

## 1. Archive file, direct

```
GET https://nsearchives.nseindia.com/content/circulars/CMTR71775.pdf
-> HTTP 200  application/pdf  Content-Length: 176256  body starts %PDF-1.7
```

That is one of the three PDFs already sitting in `A:\qp-data\` (NSE circular 172/2025, trading
holidays for 2026). The archive host serves circular PDFs to anyone, with no handshake.

## 2. Circular index, machine-readable

```
GET https://www.nseindia.com/api/circulars
-> HTTP 200  application/json; charset=utf-8  178 rows
top-level keys: data, fromDate, toDate
```

Per-row keys:

```
cirDate, cirDisplayDate, circCategory, circCompany, circDepartment,
circDisplayNo, circFileSize, circFilelink, circFilename, circNumber,
fileDept, fileExt, sub
```

A real row:

```json
{
 "cirDate": "20261211",
 "cirDisplayDate": "December 11, 2026",
 "circCategory": "Clearing",
 "circCompany": "NCL",
 "circDepartment": "NSE Clearing - Capital Market",
 "circDisplayNo": "NCL/CMPT/77937",
 "circFileSize": "206 KB",
 "circFilelink": "https://nsearchives.nseindia.in/content/circulars/CMPT77937.pdf",
 "circFilename": "CMPT77937.pdf",
 "circNumber": "77937",
 "fileDept": "CMPT",
 "fileExt": "pdf",
 "sub": "Settlement Calendar for Buyback Offer under Tender Offer scheme by Sukhjit Starch & Chemicals Limited"
}
```

## 3. What this means for P0-16

The index carries the **subject line** (`sub`), the **department** (`circDepartment`), the
**date** and a **direct link**, and the response echoes `fromDate` / `toDate`, so the endpoint
takes a date range. The transaction-charge history can therefore be found without guessing
circular numbers:

1. Walk 2005-01-01 to today in windows (quarters are a safe size — 178 rows came back for an
   unparameterised call, so the endpoint clearly caps a response).
2. Keep rows whose `sub` matches transaction charges, and whose `circDepartment` is a capital-market
   or membership department.
3. Download only those PDFs and cite each by `circDisplayNo` and `cirDate`.

Rough budget: ~88 quarterly index calls plus the matching PDFs. At ADR 0017's 4 requests a
minute that is well under an hour, one request at a time, and comfortably inside the ADR's
60-requests-per-run clause if split per decade.

## 4. Things to be careful about

- **Two hosts, two TLDs.** The index is served from `www.nseindia.com` but `circFilelink` points
  at `nsearchives.nseindia.**in**`, not `.com`. The host allowlist in `qp.data.nse_web` holds
  both; a link to any other host is refused rather than followed.
- **Undocumented.** `/api/circulars` is an internal endpoint behind the website, with no published
  contract and no stability promise. A shape change must be treated as a refusal (ADR 0017,
  consequences), not parsed around.
- **`fileExt` is not always `pdf`.** Row 3 of the sample was a `.zip`. Anything we download needs
  the same size and type limits `qp.data.third_party` already applies to third-party archives.
- **This was three requests on one day.** It says nothing about what NSE does to a client that
  makes 88 in an hour. The first run of P0-16 should be watched, and a 403 is a stop (ADR 0017,
  clause 6).
- **`cirDate` is the circular's date, not the effective date of the change it announces.** For
  cost rates the effective date is in the PDF body and is often weeks later. P0-16 must read the
  body, not the index row.
