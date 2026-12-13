# Owner downloads: verification files (P0-13)

Generated 2026-12-13 by `qp data verify-plan`. 68 sessions, chosen with random seed `20261213`: the same stored data and seed always give the same list.

Why these dates: the last stored session of each named delisted symbol; ex-dates of share splits, demergers and mergers; 2 random sessions in every year 2005 to 2026; and at least 4 sessions inside each of the three must-include periods of `config/validation.yaml`. Sessions we already hold from an official file are left out.

## Where each file comes from

Open nseindia.com, then **All Reports**, then **Archives**, then the **Capital Market** group, pick the date in the date box, and download **CM - Bhavcopy** (from 8 July 2024 the same report is called **CM-UDiFF Common Bhavcopy Final**). The same menu path as `docs/owner-downloads.md` section C. Download by hand, never by script.

Save each file under the name NSE gives it, unzipped or zipped, into `A:\qp-data\inbox\verification\` (or `QP_DATA_DIR\inbox\verification\`). The expected names are in the table. Then run `uv run qp data verify`.

| # | Date | Weekday | Expected file name | Why |
| --- | --- | --- | --- | --- |
| 1 | 2005-08-09 | Tue | `cm09AUG2005bhav.csv.zip` | random session in the year |
| 2 | 2005-10-20 | Thu | `cm20OCT2005bhav.csv.zip` | random session in the year |
| 3 | 2006-01-19 | Thu | `cm19JAN2006bhav.csv.zip` | random session in the year |
| 4 | 2006-02-15 | Wed | `cm15FEB2006bhav.csv.zip` | random session in the year |
| 5 | 2007-01-04 | Thu | `cm04JAN2007bhav.csv.zip` | random session in the year |
| 6 | 2007-01-22 | Mon | `cm22JAN2007bhav.csv.zip` | random session in the year |
| 7 | 2007-04-13 | Fri | `cm13APR2007bhav.csv.zip` | demerger ex-date of MANINDS |
| 8 | 2008-01-14 | Mon | `cm14JAN2008bhav.csv.zip` | inside must-include period 2008-01-01/2009-03-31 |
| 9 | 2008-02-06 | Wed | `cm06FEB2008bhav.csv.zip` | random session in the year |
| 10 | 2008-02-14 | Thu | `cm14FEB2008bhav.csv.zip` | inside must-include period 2008-01-01/2009-03-31 |
| 11 | 2008-11-28 | Fri | `cm28NOV2008bhav.csv.zip` | random session in the year |
| 12 | 2009-09-24 | Thu | `cm24SEP2009bhav.csv.zip` | random session in the year |
| 13 | 2009-10-16 | Fri | `cm16OCT2009bhav.csv.zip` | random session in the year |
| 14 | 2010-05-17 | Mon | `cm17MAY2010bhav.csv.zip` | split ex-date of KABRAEXTRU |
| 15 | 2010-11-24 | Wed | `cm24NOV2010bhav.csv.zip` | random session in the year |
| 16 | 2010-12-03 | Fri | `cm03DEC2010bhav.csv.zip` | random session in the year |
| 17 | 2011-02-10 | Thu | `cm10FEB2011bhav.csv.zip` | merger ex-date of SREINFRA |
| 18 | 2011-03-22 | Tue | `cm22MAR2011bhav.csv.zip` | random session in the year |
| 19 | 2011-10-19 | Wed | `cm19OCT2011bhav.csv.zip` | random session in the year |
| 20 | 2012-05-09 | Wed | `cm09MAY2012bhav.csv.zip` | random session in the year |
| 21 | 2012-09-08 | Sat | `cm08SEP2012bhav.csv.zip` | special weekend session (NSE MCP omits some of these) |
| 22 | 2012-12-06 | Thu | `cm06DEC2012bhav.csv.zip` | random session in the year |
| 23 | 2013-01-14 | Mon | `cm14JAN2013bhav.csv.zip` | random session in the year |
| 24 | 2013-07-03 | Wed | `cm03JUL2013bhav.csv.zip` | last stored session of SATYAMCOMP |
| 25 | 2013-07-10 | Wed | `cm10JUL2013bhav.csv.zip` | random session in the year |
| 26 | 2014-04-10 | Thu | `cm10APR2014bhav.csv.zip` | random session in the year |
| 27 | 2014-10-23 | Thu | `cm23OCT2014bhav.csv.zip` | random session in the year |
| 28 | 2015-01-27 | Tue | `cm27JAN2015bhav.csv.zip` | random session in the year |
| 29 | 2015-04-01 | Wed | `cm01APR2015bhav.csv.zip` | last stored session of RANBAXY |
| 30 | 2015-08-20 | Thu | `cm20AUG2015bhav.csv.zip` | random session in the year |
| 31 | 2015-11-26 | Thu | `cm26NOV2015bhav.csv.zip` | split ex-date of NATCOPHARM |
| 32 | 2016-01-05 | Tue | `cm05JAN2016bhav.csv.zip` | random session in the year |
| 33 | 2016-02-18 | Thu | `cm18FEB2016bhav.csv.zip` | random session in the year |
| 34 | 2017-07-27 | Thu | `cm27JUL2017bhav.csv.zip` | random session in the year |
| 35 | 2017-11-07 | Tue | `cm07NOV2017bhav.csv.zip` | random session in the year |
| 36 | 2018-08-06 | Mon | `cm06AUG2018bhav.csv.zip` | random session in the year |
| 37 | 2018-10-30 | Tue | `cm30OCT2018bhav.csv.zip` | random session in the year |
| 38 | 2019-06-07 | Fri | `cm07JUN2019bhav.csv.zip` | random session in the year |
| 39 | 2019-10-01 | Tue | `cm01OCT2019bhav.csv.zip` | random session in the year |
| 40 | 2020-01-27 | Mon | `cm27JAN2020bhav.csv.zip` | random session in the year |
| 41 | 2020-03-19 | Thu | `cm19MAR2020bhav.csv.zip` | last stored session of ANDHRABANK; last stored session of SYNDIBANK |
| 42 | 2020-03-20 | Fri | `cm20MAR2020bhav.csv.zip` | last stored session of ORIENTBANK |
| 43 | 2020-04-22 | Wed | `cm22APR2020bhav.csv.zip` | inside must-include period 2020-02-01/2020-06-30 |
| 44 | 2020-05-13 | Wed | `cm13MAY2020bhav.csv.zip` | random session in the year |
| 45 | 2021-02-11 | Thu | `cm11FEB2021bhav.csv.zip` | random session in the year |
| 46 | 2021-03-26 | Fri | `cm26MAR2021bhav.csv.zip` | random session in the year |
| 47 | 2022-01-06 | Thu | `cm06JAN2022bhav.csv.zip` | random session in the year |
| 48 | 2022-02-15 | Tue | `cm15FEB2022bhav.csv.zip` | random session in the year |
| 49 | 2022-04-22 | Fri | `cm22APR2022bhav.csv.zip` | inside must-include period 2022-01-01/2022-12-31 |
| 50 | 2022-10-19 | Wed | `cm19OCT2022bhav.csv.zip` | inside must-include period 2022-01-01/2022-12-31 |
| 51 | 2023-03-13 | Mon | `cm13MAR2023bhav.csv.zip` | random session in the year |
| 52 | 2023-07-12 | Wed | `cm12JUL2023bhav.csv.zip` | last stored session of HDFC |
| 53 | 2023-10-03 | Tue | `cm03OCT2023bhav.csv.zip` | random session in the year |
| 54 | 2023-11-12 | Sun | `cm12NOV2023bhav.csv.zip` | special weekend session (NSE MCP omits some of these) |
| 55 | 2024-01-20 | Sat | `cm20JAN2024bhav.csv.zip` | special weekend session (NSE MCP omits some of these) |
| 56 | 2024-03-02 | Sat | `cm02MAR2024bhav.csv.zip` | special weekend session (NSE MCP omits some of these) |
| 57 | 2024-03-19 | Tue | `cm19MAR2024bhav.csv.zip` | random session in the year |
| 58 | 2024-05-18 | Sat | `cm18MAY2024bhav.csv.zip` | special weekend session (NSE MCP omits some of these) |
| 59 | 2024-06-11 | Tue | `cm11JUN2024bhav.csv.zip` | random session in the year |
| 60 | 2025-01-08 | Wed | `BhavCopy_NSE_CM_0_0_0_20250108_F_0000.csv.zip` | split ex-date of KAMDHENU |
| 61 | 2025-02-01 | Sat | `BhavCopy_NSE_CM_0_0_0_20250201_F_0000.csv.zip` | special weekend session (NSE MCP omits some of these) |
| 62 | 2025-02-12 | Wed | `BhavCopy_NSE_CM_0_0_0_20250212_F_0000.csv.zip` | random session in the year |
| 63 | 2025-07-23 | Wed | `BhavCopy_NSE_CM_0_0_0_20250723_F_0000.csv.zip` | random session in the year |
| 64 | 2026-02-01 | Sun | `BhavCopy_NSE_CM_0_0_0_20260201_F_0000.csv.zip` | special weekend session (NSE MCP omits some of these) |
| 65 | 2026-04-30 | Thu | `BhavCopy_NSE_CM_0_0_0_20260430_F_0000.csv.zip` | demerger ex-date of VEDL |
| 66 | 2026-07-17 | Fri | `BhavCopy_NSE_CM_0_0_0_20260717_F_0000.csv.zip` | random session in the year |
| 67 | 2026-09-09 | Wed | `BhavCopy_NSE_CM_0_0_0_20260909_F_0000.csv.zip` | random session in the year |
| 68 | 2026-11-08 | Sun | `BhavCopy_NSE_CM_0_0_0_20261108_F_0000.csv.zip` | special weekend session (NSE MCP omits some of these) |
