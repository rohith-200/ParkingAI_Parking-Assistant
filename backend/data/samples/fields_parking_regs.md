# parking_regs (hi6h-neyh) — 7,788 rows

| field | type | name | filled | example | description |
| --- | --- | --- | --- | --- | --- |
| `objectid` | text | objectid | 200/200 | 4918 | An ObjectID is a unique, not null integer field used to uniquely identify rows in tables in a ESRI geodatabase |
| `agency` | text | AGENCY | 2/200 | SFMTA | The agency for which a Government Permit is allowed on that blockface |
| `regulation` | text | REGULATION | 199/200 | Time limited | Primary parking regulation applied to that blockface - Government permit, No overnight parking, RPP, Time limited, No p… |
| `days` | text | DAYS | 193/200 | M-F | Days for which regulation is in effect |
| `hours` | text | HOURS | 194/200 | 900-1800 | Hours for which regulation is in effect |
| `hrs_begin` | text | HRS_BEGIN | 197/200 | 900 |  |
| `hrs_end` | text | HRS_END | 197/200 | 1800 |  |
| `regdetails` | text | REGDETAILS | 19/200 | Previously listed as Time limited - Str… |  |
| `modified` | text | MODIFIED | 36/200 | 2015-01-07 16:00:00-08:00 |  |
| `editor` | text | EDITOR | 35/200 | Mark C. Dreger |  |
| `rpparea1` | text | RPPAREA1 | 173/200 | N |  |
| `rpparea2` | text | RPPAREA2 | 22/200 | M |  |
| `rpparea3` | text | RPPAREA3 | 5/200 | G |  |
| `fid_100` | text | FID_100 | 189/200 | 7492 |  |
| `length_ft` | text | LENGTH_FT | 193/200 | 605 |  |
| `conflict` | text | CONFLICT | 192/200 | 0 |  |
| `enacted` | text | ENACTED | 17/200 | 7/19/2016 | Month and year of MTA Board resolution passed |
| `created_us` | text | CREATED_US | 0/200 |  |  |
| `created_da` | text | CREATED_DA | 0/200 |  |  |
| `last_edite` | text | LAST_EDITE | 25/200 | mta |  |
| `last_edi_1` | text | LAST_EDI_1 | 25/200 | 1442448000000 |  |
| `hrlimit` | text | HRLIMIT | 192/200 | 2 | Max number of hours allowed for parking on that blockface (unless RPP holder) |
| `created_user` | text | CREATED_USER | 26/200 | LULUBRIEN |  |
| `created_date` | text | CREATED_DATE | 26/200 | 2025-04-28 18:02:32-07:00 |  |
| `last_edited_user` | text | LAST_EDITED_USER | 200/200 | MTA |  |
| `last_edited_date` | text | LAST_EDITED_DATE | 200/200 | 2017-05-12 17:13:15-07:00 |  |
| `rpp_sym` | text | RPP_SYM | 171/200 | black, 2.5 pt, no dash |  |
| `mtab_date` | text | MTAB_DATE | 15/200 | 2021-07-19 17:00:00-07:00 |  |
| `mtab_motion` | text | MTAB_MOTION | 8/200 | 180116-003 |  |
| `mtab_reso_text` | text | MTAB_RESO_TEXT | 6/200 | A. ESTABLISH - NO STOPPING ANYTIME – Ha… |  |
| `sym_rpp2` | text | SYM_RPP2 | 171/200 | black, 2.5 pt, no dash / 2, M-F, 900-18… |  |
| `globalid` | text | GLOBALID | 0/200 |  |  |
| `exceptions` | text | EXCEPTIONS | 196/200 | Yes. RPP holders are exempt from time l… |  |
| `from_time` | text | FROM_TIME | 194/200 | 9am |  |
| `to_time` | text | TO_TIME | 193/200 | 6pm |  |
| `shape` | multiline | shape | 199/200 | {"type": "MultiLineString", "coordinate… |  |
| `data_as_of` | calendar_date | data_as_of | 200/200 | 2017-05-12T17:13:15.000 | Timestamp when the data was last processed |
| `analysis_neighborhood` | text | analysis_neighborhood | 199/200 | Inner Richmond | Neighborhood associated with the midopint of the geographic feature |
| `supervisor_district` | text | supervisor_district | 199/200 | 1 | Current supervisor district associated with the midopint of the geographic feature |
| `data_loaded_at` | calendar_date | data_loaded_at | 200/200 | 2026-06-13T10:29:08.190 | Timestamp when the data was loaded into the Open Data Portal |
