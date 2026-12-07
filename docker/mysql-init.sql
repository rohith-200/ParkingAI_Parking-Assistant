-- Runs once, the first time the MySQL container starts with an empty volume.
-- Separate database for `pytest -m mysql`, so tests never touch your real data.
CREATE DATABASE IF NOT EXISTS parking_test CHARACTER SET utf8mb4;
GRANT ALL ON parking_test.* TO 'parking'@'%';
FLUSH PRIVILEGES;
