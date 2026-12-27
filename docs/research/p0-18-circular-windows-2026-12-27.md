# P0-18: were the circular index windows complete? (2026-12-27)

**Yes for every year 2005-2026, against what the endpoint returns. No circular was found late, so
no cost block changes.**

## What P0-16 left behind

No index response was saved, so no window could be proven from cache. P0-16's code did refuse a
response whose echoed range differed from the one asked for, but it kept only distinct counts per
year and the candidate list.

## Method

- `qp data circulars prove`: each year as two halves, 44 requests, paced at 4 a minute. Then 2025
  once as a whole year, 1 request. **45 requests, no refusal.**
- `prove` reads halves only and has no option for a whole year, so the 2025 read was a separate
  one-off call. Its exact command was not recorded. What is recorded: the response
  `20250101_20251231.json` and its manifest row (`fromDate=01-01-2025&toDate=31-12-2025`,
  2026-12-27T06:17:30Z, 15 s after the last half), under the name `prove_window()` gives a window.
  To check it without a request: `prove_window(nse_transport(), data_dir, date(2025, 1, 1),
  date(2025, 12, 31))` replays that file (6,965 rows, 6,105 distinct).
- Responses are kept in `QP_DATA_DIR/raw/nse/circular_index/` with manifest rows (the stored file
  is the parsed JSON re-written, not NSE's bytes). Re-running for these windows sends nothing.
- A window counts as complete when it echoes the range asked for, is under the row limit, and the
  year's halves match the distinct count of P0-16's whole-year search (within 5).

## The cap

The "178-row cap" in the ticket is the answer to a call with no usable range: the last seven days.
It is not a row limit. The largest response seen is **6,965 rows** (2025 whole, above 6,788 on
2026-12-13), and equals its two halves (3,240 + 3,725). The largest half here is 3,813 rows.

## 2025: four fewer than P0-16

Halves and whole year today both give 6,105 distinct circulars; P0-16 (two reads, unioned) had
6,109. P0-16 did not keep identifiers, so the four cannot be named. They were not cost candidates:
P0-16 recorded two candidates for 2025 and both are in today's reads. The index is known to omit a
circular between reads (`p0-16-circular-search-2026-12-13.md`, point 5).

## Limits of this proof

- It shows the windows were not cut. It cannot show NSE's index lists every circular it issued.
- Candidates are still chosen by the subject-line filter; a charge announced under another subject
  is not found this way.
- Rows after 2026-12-13 were read too (to 2026-12-27): no new candidate.

## Windows

| Window asked | Echoed | Rows | Distinct |
| --- | --- | --- | --- |
| 01-01-2005..30-06-2005 | 01-01-2005..30-06-2005 | 599 | 599 |
| 01-07-2005..31-12-2005 | 01-07-2005..31-12-2005 | 696 | 696 |
| 01-01-2006..30-06-2006 | 01-01-2006..30-06-2006 | 629 | 629 |
| 01-07-2006..31-12-2006 | 01-07-2006..31-12-2006 | 668 | 668 |
| 01-01-2007..30-06-2007 | 01-01-2007..30-06-2007 | 787 | 785 |
| 01-07-2007..31-12-2007 | 01-07-2007..31-12-2007 | 904 | 904 |
| 01-01-2008..30-06-2008 | 01-01-2008..30-06-2008 | 915 | 915 |
| 01-07-2008..31-12-2008 | 01-07-2008..31-12-2008 | 917 | 917 |
| 01-01-2009..30-06-2009 | 01-01-2009..30-06-2009 | 823 | 823 |
| 01-07-2009..31-12-2009 | 01-07-2009..31-12-2009 | 1151 | 1151 |
| 01-01-2010..30-06-2010 | 01-01-2010..30-06-2010 | 1312 | 1312 |
| 01-07-2010..31-12-2010 | 01-07-2010..31-12-2010 | 1558 | 1558 |
| 01-01-2011..30-06-2011 | 01-01-2011..30-06-2011 | 1567 | 1564 |
| 01-07-2011..31-12-2011 | 01-07-2011..31-12-2011 | 1469 | 1468 |
| 01-01-2012..30-06-2012 | 01-01-2012..30-06-2012 | 1450 | 1447 |
| 01-07-2012..31-12-2012 | 01-07-2012..31-12-2012 | 1296 | 1290 |
| 01-01-2013..30-06-2013 | 01-01-2013..30-06-2013 | 1339 | 1335 |
| 01-07-2013..31-12-2013 | 01-07-2013..31-12-2013 | 1674 | 1652 |
| 01-01-2014..30-06-2014 | 01-01-2014..30-06-2014 | 1659 | 1605 |
| 01-07-2014..31-12-2014 | 01-07-2014..31-12-2014 | 1519 | 1477 |
| 01-01-2015..30-06-2015 | 01-01-2015..30-06-2015 | 1653 | 1608 |
| 01-07-2015..31-12-2015 | 01-07-2015..31-12-2015 | 1376 | 1357 |
| 01-01-2016..30-06-2016 | 01-01-2016..30-06-2016 | 1237 | 1219 |
| 01-07-2016..31-12-2016 | 01-07-2016..31-12-2016 | 1256 | 1224 |
| 01-01-2017..30-06-2017 | 01-01-2017..30-06-2017 | 1376 | 1331 |
| 01-07-2017..31-12-2017 | 01-07-2017..31-12-2017 | 1434 | 1364 |
| 01-01-2018..30-06-2018 | 01-01-2018..30-06-2018 | 1668 | 1564 |
| 01-07-2018..31-12-2018 | 01-07-2018..31-12-2018 | 1724 | 1615 |
| 01-01-2019..30-06-2019 | 01-01-2019..30-06-2019 | 1735 | 1626 |
| 01-07-2019..31-12-2019 | 01-07-2019..31-12-2019 | 1836 | 1596 |
| 01-01-2020..30-06-2020 | 01-01-2020..30-06-2020 | 1988 | 1747 |
| 01-07-2020..31-12-2020 | 01-07-2020..31-12-2020 | 2249 | 1986 |
| 01-01-2021..30-06-2021 | 01-01-2021..30-06-2021 | 2149 | 1931 |
| 01-07-2021..31-12-2021 | 01-07-2021..31-12-2021 | 2319 | 2064 |
| 01-01-2022..30-06-2022 | 01-01-2022..30-06-2022 | 2216 | 1959 |
| 01-07-2022..31-12-2022 | 01-07-2022..31-12-2022 | 2661 | 2246 |
| 01-01-2023..30-06-2023 | 01-01-2023..30-06-2023 | 2683 | 2308 |
| 01-07-2023..31-12-2023 | 01-07-2023..31-12-2023 | 3105 | 2629 |
| 01-01-2024..30-06-2024 | 01-01-2024..30-06-2024 | 3152 | 2629 |
| 01-07-2024..31-12-2024 | 01-07-2024..31-12-2024 | 3665 | 3197 |
| 01-01-2025..30-06-2025 | 01-01-2025..30-06-2025 | 3240 | 2846 |
| 01-07-2025..31-12-2025 | 01-07-2025..31-12-2025 | 3725 | 3259 |
| 01-01-2026..30-06-2026 | 01-01-2026..30-06-2026 | 3307 | 2844 |
| 01-07-2026..27-12-2026 | 01-07-2026..27-12-2026 | 3813 | 3260 |

## Years, up to the search date 2026-12-13

| Year | P0-16 whole-year distinct | Halves distinct | Difference | Candidates not listed | Verdict |
| --- | --- | --- | --- | --- | --- |
| 2005 | 1295 | 1295 | 0 | 0 | complete |
| 2006 | 1297 | 1297 | 0 | 0 | complete |
| 2007 | 1689 | 1689 | 0 | 0 | complete |
| 2008 | 1832 | 1832 | 0 | 0 | complete |
| 2009 | 1974 | 1974 | 0 | 0 | complete |
| 2010 | 2870 | 2870 | 0 | 0 | complete |
| 2011 | 3032 | 3032 | 0 | 0 | complete |
| 2012 | 2737 | 2737 | 0 | 0 | complete |
| 2013 | 2987 | 2987 | 0 | 0 | complete |
| 2014 | 3082 | 3082 | 0 | 0 | complete |
| 2015 | 2965 | 2965 | 0 | 0 | complete |
| 2016 | 2443 | 2443 | 0 | 0 | complete |
| 2017 | 2695 | 2695 | 0 | 0 | complete |
| 2018 | 3179 | 3179 | 0 | 0 | complete |
| 2019 | 3222 | 3222 | 0 | 0 | complete |
| 2020 | 3733 | 3733 | 0 | 0 | complete |
| 2021 | 3995 | 3995 | 0 | 0 | complete |
| 2022 | 4205 | 4205 | 0 | 0 | complete |
| 2023 | 4937 | 4937 | 0 | 0 | complete |
| 2024 | 5826 | 5826 | 0 | 0 | complete |
| 2025 | 6109 | 6105 | -4 | 0 | complete |
| 2026 | 5822 | 5822 | 0 | 0 | complete |

## Late circulars: none

Listed in the note but not in these reads: none.
