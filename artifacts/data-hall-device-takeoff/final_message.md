# Summary

Register: 6 requirements, 6 verified mechanically, 0 open, 4 needing a reader's judgement. Runtime 481 s.

## Verification of the register

| id | severity | requirement | evidence |
| --- | --- | --- | --- |
| R1 | pass | The takeoff output file shall be formatted as a CSV named takeoff.csv containing one row p | /filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/output/takeoff.csv exists |
| R2 | pass | The locations output file shall be formatted as a CSV named locations.csv with columns she | /filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/output/locations.csv exists |
| R3 | pass | The bill of materials output file shall be formatted as a CSV named bom.csv with columns l | /filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/output/bom.csv exists |
| R4 | pass | The register output file shall be formatted as a CSV named register.csv containing every r | /filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/output/register.csv exists |
| R5 | pass | The basis document shall be formatted as a markdown file named basis.md explaining countin | /filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/output/basis.md exists |
| R6 | pass | All delivery files must be packaged into a single zip archive named submission.zip under t | /filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/output/submission.zip exists |
| units | warn | deliverable mixes imperial and metric units | 26 imperial and 15 metric unit tokens, no explicit conversion block found |
| units | warn | deliverable mixes imperial and metric units | 17 imperial and 6 metric unit tokens, no explicit conversion block found |
| units | warn | deliverable mixes imperial and metric units | 10 imperial and 3 metric unit tokens, no explicit conversion block found |
| units | warn | deliverable mixes imperial and metric units | 6 imperial and 4 metric unit tokens, no explicit conversion block found |

Every requirement the register could check mechanically is closed.

## Deliverables

- `/filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/README.md`
- `/filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/addenda/ADD-02_addendum_two.md`
- `/filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/criteria/takeoff_criteria_manual.md`
- `/filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/drawings/E-002_device_and_mounting_schedule.md`
- `/filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/drawings/T-002_codes_general_notes.md`
- `/filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/output/basis.md`
- `/filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/output/bom.csv`
- `/filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/output/locations.csv`
- `/filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/output/register.csv`
- `/filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/output/submission.zip`
- `/filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/output/takeoff.csv`
- `/filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/product_data/device_catalogue_2026.md`
- `/filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/product_data/price_list_2026Q2.md`
- `/filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/project/OPR.md`
- `/filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/spec/07_84_00_firestopping.md`
- `/filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/spec/26_05_33_raceways_and_boxes.md`
- `/filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/spec/26_20_00_wiring_devices.md`
- `/filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/spec/28_31_76_fire_detection_and_alarm.md`
- `/filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/task.md`