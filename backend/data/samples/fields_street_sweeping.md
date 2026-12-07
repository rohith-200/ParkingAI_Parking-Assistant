# street_sweeping (yhqp-riqs) — 37,878 rows

| field | type | name | filled | example | description |
| --- | --- | --- | --- | --- | --- |
| `cnn` | text | CNN | 200/200 | 8753101 | Centerline network number – unique identifier for every street segment in CCSF basemap |
| `corridor` | text | Corridor | 200/200 | Market St | Street Name |
| `limits` | text | Limits | 200/200 | Larkin St - Polk St | From / To Streets |
| `cnnrightleft` | text | CNNRightLeft | 200/200 | L | Side of Street Swept (L=Left, R=Right) |
| `blockside` | text | BlockSide | 197/200 | SouthEast | Cardinal Side of Street (North, South, etc.) |
| `fullname` | text | FullName | 200/200 | Tuesday | Full Name of day of the Week or abbreviated day of week + week of the month serviced |
| `weekday` | text | WeekDay | 200/200 | Tues | Abbreviated day of week serviced |
| `fromhour` | number | FromHour | 200/200 | 5 | Start hour of service in 24 hour format |
| `tohour` | number | ToHour | 200/200 | 6 | End hour of service in 24 hour format |
| `week1` | number | Week1 | 200/200 | 1 | 1= serviced on the first week of the month |
| `week2` | number | Week2 | 200/200 | 1 | 1= serviced on the second week of the month |
| `week3` | number | Week3 | 200/200 | 1 | 1= serviced on the third week of the month |
| `week4` | number | Week4 | 200/200 | 1 | 1= serviced on the fourth week of the month |
| `week5` | number | Week5 | 200/200 | 1 | 1= serviced on the fifth week of the month |
| `holidays` | number | Holidays | 200/200 | 0 | 1= swept on holidays |
| `blocksweepid` | number | BlockSweepID | 200/200 | 1640782 | Unique ID for this dataset |
| `line` | line | Line | 200/200 | {"type": "LineString", "coordinates": [… | Represents vector geometry objects on a map |
