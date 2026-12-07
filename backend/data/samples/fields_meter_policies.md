# meter_policies (qq7v-hds4) — 884,845 rows

| field | type | name | filled | example | description |
| --- | --- | --- | --- | --- | --- |
| `revisiondate` | calendar_date | RevisionDate | 0/200 |  | Last datetime when the schedule was updated |
| `startdate` | calendar_date | StartDate | 200/200 | 2026-11-10T00:00:00.000 | Start date when policy is effective from |
| `enddate` | calendar_date | EndDate | 200/200 | 2200-12-31T00:00:00.000 | End date when policy is effective to |
| `postid` | text | PostID | 200/200 | 102-02990 | Post ID is unique meter identifier |
| `parkingspaceid` | number | ParkingSpaceID | 200/200 | 123238 | Primary key in SFMTA inventory |
| `mspaystationid` | text | MSPayStationID | 0/200 |  | Multispace pay station ID |
| `spacenumber` | text | SpaceNumber | 0/200 |  | Space number at Multispace pay station |
| `dayofweek` | text | DayOfWeek | 200/200 | Mo | Day of week |
| `starttime` | text | StartTime | 200/200 | 4:30 | Time bucket start time |
| `endtime` | text | EndTime | 200/200 | 9:00 | Time bucket end time |
| `scheduletype` | text | ScheduleType | 200/200 | PRE | Schedule type |
| `hourlyrate` | number | HourlyRate | 84/200 | 5.75 | Hourly rate |
| `capcolor` | text | CapColor | 0/200 |  | Meter cap color |
| `timelimitminutes` | number | TimeLimitMinutes | 121/200 | 240 | Time limit for particular time bucket |
| `pk_mapi` | number | PK_MAPI | 200/200 | 2 | Unique row identifier |
