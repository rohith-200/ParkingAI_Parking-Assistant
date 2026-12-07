# parking_meters (8vzz-qzz9) — 38,847 rows

| field | type | name | filled | example | description |
| --- | --- | --- | --- | --- | --- |
| `objectid` | number | OBJECTID | 200/200 | 20656760 |  |
| `parking_space_id` | number | PARKING_SPACE_ID | 0/200 |  | Parking Space ID, connected to the physical location rather than the meter |
| `post_id` | text | POST_ID | 200/200 | 701-09220 | Unique identifier of meter |
| `ms_pay_station_id` | text | MS_PAY_STATION_ID | 200/200 | - |  |
| `ms_space_num` | number | MS_SPACE_NUM | 200/200 | 0 |  |
| `sensor_flag` | text | SENSOR_FLAG | 0/200 |  | If there was an active occupancy sensor located at the space during the SFpark pilot (until Dec 2013)--N- No,Y - Yes |
| `on_offstreet_type` | text | ON_OFFSTREET_TYPE | 200/200 | ON | Whether the space is on the street or off‐street, e.g. metered parking lot--OFF Off‐street,ON On‐street |
| `osp_id` | number | OSP_ID | 0/200 |  | Unique identifier of SFMTA‐owned off‐street parking space--Null - Meter located on‐street,890 - Pier 48 Lot,891 - Pier … |
| `jurisdiction` | text | JURISDICTION | 200/200 | SFMTA | Agency which manages the meter--PORT - Port of San Francisco,SFMTA - San Francisco Municipal Transportation Agency |
| `pm_district_id` | number | PM_DISTRICT_ID | 200/200 | 15 | Parking Management District ID |
| `blockface_id` | number | BLOCKFACE_ID | 200/200 | 701092 | Blockface (side of street) ID |
| `active_meter_flag` | text | ACTIVE_METER_FLAG | 200/200 | M | Status of meter: M - Active, T - Temporarily inactive, P - pay-by-license plate paystation, L - Legislated for future m… |
| `reason_code` | text | REASON_CODE | 200/200 | - |  |
| `smart_meter_flag` | text | SMART_METER_FLAG | 0/200 |  |  |
| `meter_type` | text | METER_TYPE | 200/200 | SS | How many spaces the meter manages-SS - Single‐space,MS - Multi‐space |
| `meter_vendor` | text | METER_VENDOR | 200/200 | IPS | Meter vendor |
| `meter_model` | text | METER_MODEL | 200/200 | M5 | Meter model |
| `cap_color` | text | CAP_COLOR | 200/200 | Grey | Cap color describes the use and restrictions of the meter--Black - Motorcycle parking,Brown - Tour bus parking,Green - … |
| `pco_beat` | text | PCO_BEAT | 0/200 |  |  |
| `old_rate_area` | text | OLD_RATE_AREA | 0/200 |  | Hourly rate zone of the meter; some variations within each zone--Area 1 - Downtown primarily $3.50,Area 2 -Surrounding … |
| `street_id` | number | STREET_ID | 200/200 | 701 | Street identifier |
| `street_name` | text | STREET_NAME | 200/200 | VAN NESS AVE | Street name |
| `street_num` | number | STREET_NUM | 200/200 | 922 | Approximate street number of meter |
| `parity_digit_position` | text | PARITY_DIGIT_POSITION | 0/200 |  |  |
| `street_seg_ctrln_id` | number | STREET_SEG_CTRLN_ID | 200/200 | 13151202 | Street segment centerline identifier |
| `orientation` | number | ORIENTATION | 0/200 |  |  |
| `longitude` | number | LONGITUDE | 200/200 | -122.4209858009 | Longitude of meter |
| `latitude` | number | LATITUDE | 200/200 | 37.7845298004 | Latitude of meter |
| `legislation_ref` | text | LEGISLATION_REF | 0/200 |  |  |
| `legislation_dt` | text | LEGISLATION_DT | 0/200 |  |  |
| `work_order` | text | WORK_ORDER | 0/200 |  | Work order number |
| `comments` | text | COMMENTS | 0/200 |  |  |
| `collection_route` | text | COLLECTION_ROUTE | 157/200 | DPT MOS |  |
| `collection_subroute` | text | COLLECTION_SUBROUTE | 157/200 | DPT MOS |  |
| `pmr_route` | text | PMR_ROUTE | 200/200 | E-4 |  |
| `nfc_key` | text | NFC_KEY | 0/200 |  |  |
| `spt_code` | text | SPT_CODE | 0/200 |  |  |
| `collection_route_desc` | text | COLLECTION_ROUTE_DESC | 126/200 | Divisadero St: Sacramento St |  |
| `collection_subroute_desc` | text | COLLECTION_SUBROUTE_DESC | 126/200 | Divisadero-Sacramento |  |
| `shape` | point | shape | 200/200 | {"type": "Point", "coordinates": [-122.… |  |
| `data_as_of` | calendar_date | data_as_of | 200/200 | 2026-11-07T02:12:13.000 | Timestamp when the data was last processed |
| `data_loaded_at` | calendar_date | data_loaded_at | 200/200 | 2026-11-07T10:24:55.000 | Timestamp when the data was loaded into the Open Data Portal |
| `analysis_neighborhood` | text | analysis_neighborhood | 200/200 | Tenderloin | Neighborhood associated with the midpoint of the geographic feature |
| `supervisor_district` | text | supervisor_district | 200/200 | 5 | Current supervisor district associated with the midopint of the geographic feature |
| `:@computed_region_ajp5_b2md` | number | Analysis Neighborhoods | 200/200 | 36 | This column was automatically created in order to record in what polygon from the dataset 'Analysis Neighborhoods' (ajp… |
| `:@computed_region_jwn9_ihcz` | number | Neighborhoods | 200/200 | 20 | This column was automatically created in order to record in what polygon from the dataset 'Neighborhoods' (jwn9-ihcz) t… |
| `:@computed_region_6qbp_sg9q` | number | SF Find Neighborhoods | 200/200 | 20 | This column was automatically created in order to record in what polygon from the dataset 'SF Find Neighborhoods' (6qbp… |
| `:@computed_region_qgnn_b9vv` | number | Current Police Districts | 200/200 | 4 | This column was automatically created in order to record in what polygon from the dataset 'Current Police Districts' (q… |
| `:@computed_region_26cr_cadq` | number | Current Supervisor Districts | 200/200 | 10 | This column was automatically created in order to record in what polygon from the dataset 'Current Supervisor Districts… |
