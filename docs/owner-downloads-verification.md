# Owner downloads: verification files (P0-13)

Generated 2026-12-13 by `qp data verify-plan`. 69 sessions, chosen with random seed `20261213`: the same stored data and seed always give the same list.

Why these dates: the last stored session of each named delisted symbol; ex-dates of share splits, demergers and mergers; 2 random sessions in every year 2005 to 2026; and at least 4 sessions inside each of the three must-include periods of `config/validation.yaml`. Sessions we already hold from an official file are left out.

## Where each file comes from

Open nseindia.com, then **All Reports**, then **Archives**, then the **Capital Market** group, pick the date in the date box, and download **CM - Bhavcopy** (from 8 July 2024 the same report is called **CM-UDiFF Common Bhavcopy Final**). The same menu path as `docs/owner-downloads.md` section C. Download by hand, never by script.

Save each file under the name NSE gives it, unzipped or zipped, into `A:\qp-data\inbox\verification\` (or `QP_DATA_DIR\inbox\verification\`). The expected names are in the table. Then run `uv run qp data verify`.

| # | Date | Weekday | Expected file name | Why |
| --- | --- | --- | --- | --- |
| 1 | 2005-05-30 | Mon | `cm30MAY2005bhav.csv.zip` | random session in the year |
| 2 | 2005-10-20 | Thu | `cm20OCT2005bhav.csv.zip` | random session in the year |
| 3 | 2006-01-23 | Mon | `cm23JAN2006bhav.csv.zip` | random session in the year |
| 4 | 2006-07-11 | Tue | `cm11JUL2006bhav.csv.zip` | random session in the year |
| 5 | 2007-01-03 | Wed | `cm03JAN2007bhav.csv.zip` | random session in the year |
| 6 | 2007-04-13 | Fri | `cm13APR2007bhav.csv.zip` | demerger ex-date of MANINDS |
| 7 | 2007-07-11 | Wed | `cm11JUL2007bhav.csv.zip` | random session in the year |
| 8 | 2008-02-13 | Wed | `cm13FEB2008bhav.csv.zip` | inside must-include period 2008-01-01/2009-03-31 |
| 9 | 2008-06-16 | Mon | `cm16JUN2008bhav.csv.zip` | random session in the year |
| 10 | 2008-07-18 | Fri | `cm18JUL2008bhav.csv.zip` | random session in the year |
| 11 | 2008-10-24 | Fri | `cm24OCT2008bhav.csv.zip` | inside must-include period 2008-01-01/2009-03-31 |
| 12 | 2009-06-01 | Mon | `cm01JUN2009bhav.csv.zip` | random session in the year |
| 13 | 2009-11-09 | Mon | `cm09NOV2009bhav.csv.zip` | random session in the year |
| 14 | 2010-05-17 | Mon | `cm17MAY2010bhav.csv.zip` | split ex-date of KABRAEXTRU |
| 15 | 2010-06-22 | Tue | `cm22JUN2010bhav.csv.zip` | random session in the year |
| 16 | 2010-09-15 | Wed | `cm15SEP2010bhav.csv.zip` | random session in the year |
| 17 | 2011-02-10 | Thu | `cm10FEB2011bhav.csv.zip` | merger ex-date of SREINFRA |
| 18 | 2011-03-09 | Wed | `cm09MAR2011bhav.csv.zip` | random session in the year |
| 19 | 2011-12-22 | Thu | `cm22DEC2011bhav.csv.zip` | random session in the year |
| 20 | 2012-04-03 | Tue | `cm03APR2012bhav.csv.zip` | random session in the year |
| 21 | 2012-07-06 | Fri | `cm06JUL2012bhav.csv.zip` | random session in the year |
| 22 | 2012-09-08 | Sat | `cm08SEP2012bhav.csv.zip` | special weekend session (NSE MCP omits some of these) |
| 23 | 2013-02-18 | Mon | `cm18FEB2013bhav.csv.zip` | random session in the year |
| 24 | 2013-07-03 | Wed | `cm03JUL2013bhav.csv.zip` | last stored session of SATYAMCOMP |
| 25 | 2013-11-26 | Tue | `cm26NOV2013bhav.csv.zip` | random session in the year |
| 26 | 2014-04-29 | Tue | `cm29APR2014bhav.csv.zip` | random session in the year |
| 27 | 2014-07-11 | Fri | `cm11JUL2014bhav.csv.zip` | random session in the year |
| 28 | 2015-01-23 | Fri | `cm23JAN2015bhav.csv.zip` | random session in the year |
| 29 | 2015-04-01 | Wed | `cm01APR2015bhav.csv.zip` | last stored session of RANBAXY |
| 30 | 2015-07-02 | Thu | `cm02JUL2015bhav.csv.zip` | random session in the year |
| 31 | 2015-11-26 | Thu | `cm26NOV2015bhav.csv.zip` | split ex-date of NATCOPHARM |
| 32 | 2016-04-18 | Mon | `cm18APR2016bhav.csv.zip` | random session in the year |
| 33 | 2016-12-06 | Tue | `cm06DEC2016bhav.csv.zip` | random session in the year |
| 34 | 2017-04-21 | Fri | `cm21APR2017bhav.csv.zip` | random session in the year |
| 35 | 2017-11-28 | Tue | `cm28NOV2017bhav.csv.zip` | random session in the year |
| 36 | 2018-05-17 | Thu | `cm17MAY2018bhav.csv.zip` | random session in the year |
| 37 | 2018-09-18 | Tue | `cm18SEP2018bhav.csv.zip` | random session in the year |
| 38 | 2019-01-14 | Mon | `cm14JAN2019bhav.csv.zip` | random session in the year |
| 39 | 2019-09-03 | Tue | `cm03SEP2019bhav.csv.zip` | random session in the year |
| 40 | 2020-01-21 | Tue | `cm21JAN2020bhav.csv.zip` | random session in the year |
| 41 | 2020-03-19 | Thu | `cm19MAR2020bhav.csv.zip` | last stored session of ANDHRABANK; last stored session of SYNDIBANK |
| 42 | 2020-03-20 | Fri | `cm20MAR2020bhav.csv.zip` | last stored session of ORIENTBANK |
| 43 | 2020-03-27 | Fri | `cm27MAR2020bhav.csv.zip` | inside must-include period 2020-02-01/2020-06-30 |
| 44 | 2020-06-30 | Tue | `cm30JUN2020bhav.csv.zip` | inside must-include period 2020-02-01/2020-06-30 |
| 45 | 2020-09-21 | Mon | `cm21SEP2020bhav.csv.zip` | random session in the year |
| 46 | 2021-01-22 | Fri | `cm22JAN2021bhav.csv.zip` | random session in the year |
| 47 | 2021-07-02 | Fri | `cm02JUL2021bhav.csv.zip` | random session in the year |
| 48 | 2022-05-11 | Wed | `cm11MAY2022bhav.csv.zip` | inside must-include period 2022-01-01/2022-12-31 |
| 49 | 2022-05-19 | Thu | `cm19MAY2022bhav.csv.zip` | random session in the year |
| 50 | 2022-08-04 | Thu | `cm04AUG2022bhav.csv.zip` | random session in the year |
| 51 | 2022-12-22 | Thu | `cm22DEC2022bhav.csv.zip` | inside must-include period 2022-01-01/2022-12-31 |
| 52 | 2023-03-20 | Mon | `cm20MAR2023bhav.csv.zip` | random session in the year |
| 53 | 2023-07-12 | Wed | `cm12JUL2023bhav.csv.zip` | last stored session of HDFC |
| 54 | 2023-08-09 | Wed | `cm09AUG2023bhav.csv.zip` | random session in the year |
| 55 | 2023-11-12 | Sun | `cm12NOV2023bhav.csv.zip` | special weekend session (NSE MCP omits some of these) |
| 56 | 2024-01-20 | Sat | `cm20JAN2024bhav.csv.zip` | special weekend session (NSE MCP omits some of these) |
| 57 | 2024-03-02 | Sat | `cm02MAR2024bhav.csv.zip` | special weekend session (NSE MCP omits some of these) |
| 58 | 2024-04-12 | Fri | `cm12APR2024bhav.csv.zip` | random session in the year |
| 59 | 2024-05-18 | Sat | `cm18MAY2024bhav.csv.zip` | special weekend session (NSE MCP omits some of these) |
| 60 | 2024-07-22 | Mon | `BhavCopy_NSE_CM_0_0_0_20240722_F_0000.csv.zip` | random session in the year |
| 61 | 2025-01-08 | Wed | `BhavCopy_NSE_CM_0_0_0_20250108_F_0000.csv.zip` | split ex-date of KAMDHENU |
| 62 | 2025-02-01 | Sat | `BhavCopy_NSE_CM_0_0_0_20250201_F_0000.csv.zip` | special weekend session (NSE MCP omits some of these) |
| 63 | 2025-05-09 | Fri | `BhavCopy_NSE_CM_0_0_0_20250509_F_0000.csv.zip` | random session in the year |
| 64 | 2025-12-29 | Mon | `BhavCopy_NSE_CM_0_0_0_20251229_F_0000.csv.zip` | random session in the year |
| 65 | 2026-02-01 | Sun | `BhavCopy_NSE_CM_0_0_0_20260201_F_0000.csv.zip` | special weekend session (NSE MCP omits some of these) |
| 66 | 2026-04-10 | Fri | `BhavCopy_NSE_CM_0_0_0_20260410_F_0000.csv.zip` | random session in the year |
| 67 | 2026-04-30 | Thu | `BhavCopy_NSE_CM_0_0_0_20260430_F_0000.csv.zip` | demerger ex-date of VEDL |
| 68 | 2026-07-03 | Fri | `BhavCopy_NSE_CM_0_0_0_20260703_F_0000.csv.zip` | random session in the year |
| 69 | 2026-11-08 | Sun | `BhavCopy_NSE_CM_0_0_0_20261108_F_0000.csv.zip` | special weekend session (NSE MCP omits some of these) |
