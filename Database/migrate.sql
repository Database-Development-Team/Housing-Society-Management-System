-- ============================================================
-- Residia - MIGRATION SCRIPT (Oracle 11g XE)
-- Upgrade an EXISTING database to the latest version
-- WITHOUT dropping tables or re-running schema.sql.
--
-- Run as the HSMS_APP user in Oracle SQL Developer.
-- Run it section by section (F5 / Run Script), and
-- COMMIT after each section. If one statement reports
--   ORA-00904 (column does not exist)
--   ORA-00955 (name is already used by an existing object)
--   ORA-02443 (constraint does not exist)
--   ORA-02264 (constraint name already used)
-- that step was already done - skip it and continue.
-- Do NOT run schema.sql again: it would try to
-- re-create tables that already exist.
--
-- Sections 6b, 7 and 8 can be re-run safely.
-- ============================================================

-- ------------------------------------------------------------
-- 0. OPTIONAL BACKUP (recommended, takes seconds)
--    Creates a copy of the four tables this script changes.
--    Drop these _BAK tables after you have verified the app.
-- ------------------------------------------------------------
CREATE TABLE TENANT_BAK AS SELECT * FROM TENANT;
CREATE TABLE VEHICLE_BAK AS SELECT * FROM VEHICLE;
CREATE TABLE EMPLOYEE_BAK AS SELECT * FROM EMPLOYEE;
CREATE TABLE MAINTENANCE_BILL_BAK AS SELECT * FROM MAINTENANCE_BILL;
COMMIT;

-- ------------------------------------------------------------
-- 0b. CHECKS - read-only, run first to see what you have
-- ------------------------------------------------------------
SELECT COUNT(*) AS TENANTS FROM TENANT;
SELECT COUNT(*) AS VEHICLES FROM VEHICLE;
SELECT COUNT(*) AS EMPLOYEES FROM EMPLOYEE;
SELECT COUNT(*) AS BILLS FROM MAINTENANCE_BILL;
SELECT DISTINCT SHIFT_TIMING FROM EMPLOYEE;
SELECT DISTINCT CONSTRUCTION_STATUS FROM HOUSE;
SELECT MAX(VISITOR_ID) AS MAX_VISITOR FROM VISITOR;
SELECT MAX(EMPLOYEE_ID) AS MAX_EMPLOYEE FROM EMPLOYEE;
SELECT MAX(FACILITY_ID) AS MAX_FACILITY FROM FACILITY;
SELECT MAX(BILL_ID) AS MAX_BILL FROM MAINTENANCE_BILL;
SELECT MAX(COMPLAINT_ID) AS MAX_COMPLAINT FROM COMPLAINT;
SELECT MAX(BOOKING_ID) AS MAX_BOOKING FROM BOOKING;

-- ------------------------------------------------------------
-- 1. TENANTS - remove address proof
--    Drops only that one column. No tenant rows are deleted.
-- ------------------------------------------------------------
ALTER TABLE TENANT DROP COLUMN ADDRESS_PROOF;
COMMIT;

-- ------------------------------------------------------------
-- 2. VEHICLES - remove parking sticker information
--    Drops the unique constraint first, then the two columns.
--    No vehicle rows are deleted.
-- ------------------------------------------------------------
ALTER TABLE VEHICLE DROP CONSTRAINT UQ_VEHICLE_STICKER;
ALTER TABLE VEHICLE DROP COLUMN PARKING_STICKER_NO;
ALTER TABLE VEHICLE DROP COLUMN STICKER_EXPIRY_DATE;
COMMIT;

-- ------------------------------------------------------------
-- 3. EMPLOYEES - shift timing becomes DAY / NIGHT only
--    Step A: clean the existing values FIRST.
--    NULL becomes DAY. Anything that looks like a night
--    shift becomes NIGHT. Everything else becomes DAY.
--    Step B: only then shrink the column and add the check.
--    If Step B fails, a value is still longer than 10
--    characters or is not DAY/NIGHT - re-run the SELECT
--    DISTINCT in section 0b and fix that row first.
-- ------------------------------------------------------------
UPDATE EMPLOYEE
SET SHIFT_TIMING = 'DAY'
WHERE SHIFT_TIMING IS NULL;

UPDATE EMPLOYEE
SET SHIFT_TIMING = CASE
    WHEN UPPER(SHIFT_TIMING) LIKE '%NIGHT%'
      OR SHIFT_TIMING LIKE '%18:00%'
      OR SHIFT_TIMING LIKE '%19:00%'
      OR SHIFT_TIMING LIKE '%20:00%'
      OR SHIFT_TIMING LIKE '%21:00%'
      OR SHIFT_TIMING LIKE '%22:00%'
    THEN 'NIGHT'
    ELSE 'DAY'
END
WHERE SHIFT_TIMING NOT IN ('DAY', 'NIGHT');
COMMIT;

SELECT DISTINCT SHIFT_TIMING FROM EMPLOYEE;
-- The result above must show only DAY and/or NIGHT.
-- If it shows anything else, fix those rows before Step B.

ALTER TABLE EMPLOYEE MODIFY SHIFT_TIMING VARCHAR2(10) DEFAULT 'DAY' NOT NULL;
ALTER TABLE EMPLOYEE ADD CONSTRAINT CHK_EMPLOYEE_SHIFT
    CHECK (SHIFT_TIMING IN ('DAY', 'NIGHT'));
COMMIT;

-- ------------------------------------------------------------
-- 4. LOGIN - new APP_USER table (new table only, nothing dropped)
--    If ORA-00955 appears, the table already exists - skip it.
-- ------------------------------------------------------------
CREATE TABLE APP_USER
(
    USER_ID NUMBER,

    USERNAME VARCHAR2(50) NOT NULL,

    PASSWORD_HASH VARCHAR2(255) NOT NULL,

    FULL_NAME VARCHAR2(100) NOT NULL,

    ROLE VARCHAR2(20) DEFAULT 'ADMIN' NOT NULL,

    STATUS VARCHAR2(10) DEFAULT 'ACTIVE' NOT NULL,

    CREATED_DATE DATE DEFAULT SYSDATE,

    CONSTRAINT PK_APP_USER
        PRIMARY KEY (USER_ID),

    CONSTRAINT UQ_APP_USER_USERNAME
        UNIQUE (USERNAME),

    CONSTRAINT CHK_APP_USER_ROLE
        CHECK (ROLE IN ('ADMIN', 'SECURITY', 'STAFF', 'RESIDENT')),

    CONSTRAINT CHK_APP_USER_STATUS
        CHECK (STATUS IN ('ACTIVE', 'INACTIVE'))
);
COMMIT;

-- Demo logins (passwords are hashed, never stored in plain text).
-- Each insert is skipped if that username already exists.

INSERT INTO APP_USER (USER_ID, USERNAME, PASSWORD_HASH, FULL_NAME, ROLE, STATUS)
SELECT 1, 'admin', 'scrypt:32768:8:1$TbqN8HkkJqSRhcda$98ad5bce7acef20dc7044f98be06ee08d3e4331d24a70e7c60d6c74b641017f1b5bd284d744645db297a66762b98ada8575e600c360b1ad73a491bc60741acec', 'Society Admin', 'ADMIN', 'ACTIVE'
FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM APP_USER WHERE USERNAME = 'admin');

INSERT INTO APP_USER (USER_ID, USERNAME, PASSWORD_HASH, FULL_NAME, ROLE, STATUS)
SELECT 2, 'security', 'scrypt:32768:8:1$46U9DA6uFXlA5Xsa$9bf6045d965918c5cbfa9cfabb7ab64406c002c502b10ff1ebb9c697f6ca2003404fc5d242cc41b6d8b75235ae4b6409942bb3bbcd3e79593271e533b117d452', 'Gate Security', 'SECURITY', 'ACTIVE'
FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM APP_USER WHERE USERNAME = 'security');

INSERT INTO APP_USER (USER_ID, USERNAME, PASSWORD_HASH, FULL_NAME, ROLE, STATUS)
SELECT 3, 'staff', 'scrypt:32768:8:1$LW8jRP41npcrxzJR$b7503f64a5394f766a8d4e487fd21b3168e120a50f592691b84b17c98fbd45d6cc1cbf72efc511edb36c7e66bbb62645508a7edcdf973a4cf40267d18fe29579', 'Maintenance Staff', 'STAFF', 'ACTIVE'
FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM APP_USER WHERE USERNAME = 'staff');
COMMIT;

-- ------------------------------------------------------------
-- 5. MISSING SEQUENCES - create only if they do not exist
--    Each one starts at MAX(id) + 1 in its table, so it can
--    never generate an ID that already exists. Existing
--    sequences (OWNER, HOUSE, RESIDENT, TENANT, LEASE,
--    VEHICLE) are NOT touched - do not drop/re-create them.
-- ------------------------------------------------------------
DECLARE
    v_exists NUMBER;
    v_next   NUMBER;
BEGIN
    SELECT COUNT(*) INTO v_exists FROM USER_SEQUENCES
    WHERE SEQUENCE_NAME = 'SEQ_VISITOR_ID';
    IF v_exists = 0 THEN
        SELECT NVL(MAX(VISITOR_ID), 0) + 1 INTO v_next FROM VISITOR;
        EXECUTE IMMEDIATE 'CREATE SEQUENCE SEQ_VISITOR_ID START WITH '
            || v_next || ' INCREMENT BY 1 NOCACHE NOCYCLE';
    END IF;
END;
/

DECLARE
    v_exists NUMBER;
    v_next   NUMBER;
BEGIN
    SELECT COUNT(*) INTO v_exists FROM USER_SEQUENCES
    WHERE SEQUENCE_NAME = 'SEQ_EMPLOYEE_ID';
    IF v_exists = 0 THEN
        SELECT NVL(MAX(EMPLOYEE_ID), 0) + 1 INTO v_next FROM EMPLOYEE;
        EXECUTE IMMEDIATE 'CREATE SEQUENCE SEQ_EMPLOYEE_ID START WITH '
            || v_next || ' INCREMENT BY 1 NOCACHE NOCYCLE';
    END IF;
END;
/

DECLARE
    v_exists NUMBER;
    v_next   NUMBER;
BEGIN
    SELECT COUNT(*) INTO v_exists FROM USER_SEQUENCES
    WHERE SEQUENCE_NAME = 'SEQ_FACILITY_ID';
    IF v_exists = 0 THEN
        SELECT NVL(MAX(FACILITY_ID), 0) + 1 INTO v_next FROM FACILITY;
        EXECUTE IMMEDIATE 'CREATE SEQUENCE SEQ_FACILITY_ID START WITH '
            || v_next || ' INCREMENT BY 1 NOCACHE NOCYCLE';
    END IF;
END;
/

DECLARE
    v_exists NUMBER;
    v_next   NUMBER;
BEGIN
    SELECT COUNT(*) INTO v_exists FROM USER_SEQUENCES
    WHERE SEQUENCE_NAME = 'SEQ_MAINTENANCE_BILL_ID';
    IF v_exists = 0 THEN
        SELECT NVL(MAX(BILL_ID), 0) + 1 INTO v_next FROM MAINTENANCE_BILL;
        EXECUTE IMMEDIATE 'CREATE SEQUENCE SEQ_MAINTENANCE_BILL_ID START WITH '
            || v_next || ' INCREMENT BY 1 NOCACHE NOCYCLE';
    END IF;
END;
/

DECLARE
    v_exists NUMBER;
    v_next   NUMBER;
BEGIN
    SELECT COUNT(*) INTO v_exists FROM USER_SEQUENCES
    WHERE SEQUENCE_NAME = 'SEQ_COMPLAINT_ID';
    IF v_exists = 0 THEN
        SELECT NVL(MAX(COMPLAINT_ID), 0) + 1 INTO v_next FROM COMPLAINT;
        EXECUTE IMMEDIATE 'CREATE SEQUENCE SEQ_COMPLAINT_ID START WITH '
            || v_next || ' INCREMENT BY 1 NOCACHE NOCYCLE';
    END IF;
END;
/

DECLARE
    v_exists NUMBER;
    v_next   NUMBER;
BEGIN
    SELECT COUNT(*) INTO v_exists FROM USER_SEQUENCES
    WHERE SEQUENCE_NAME = 'SEQ_BOOKING_ID';
    IF v_exists = 0 THEN
        SELECT NVL(MAX(BOOKING_ID), 0) + 1 INTO v_next FROM BOOKING;
        EXECUTE IMMEDIATE 'CREATE SEQUENCE SEQ_BOOKING_ID START WITH '
            || v_next || ' INCREMENT BY 1 NOCACHE NOCYCLE';
    END IF;
END;
/

DECLARE
    v_exists NUMBER;
    v_next   NUMBER;
BEGIN
    SELECT COUNT(*) INTO v_exists FROM USER_SEQUENCES
    WHERE SEQUENCE_NAME = 'SEQ_APP_USER_ID';
    IF v_exists = 0 THEN
        SELECT NVL(MAX(USER_ID), 0) + 1 INTO v_next FROM APP_USER;
        EXECUTE IMMEDIATE 'CREATE SEQUENCE SEQ_APP_USER_ID START WITH '
            || v_next || ' INCREMENT BY 1 NOCACHE NOCYCLE';
    END IF;
END;
/
COMMIT;

-- ------------------------------------------------------------
-- 6. BILLS - recalculate existing bills at the fixed rate
--    500 PKR per marla per month, due on the 15th.
--    This only changes TOTAL_AMOUNT and DUE_DATE on bills
--    that already exist. It deletes no bills.
-- ------------------------------------------------------------
UPDATE MAINTENANCE_BILL B
SET TOTAL_AMOUNT = (
        SELECT H.SIZE_IN_MARLA * 500
        FROM HOUSE H
        WHERE H.HOUSE_ID = B.HOUSE_ID
    ),
    DUE_DATE = TRUNC(BILLING_MONTH, 'MM') + 14
WHERE EXISTS (
    SELECT 1 FROM HOUSE H WHERE H.HOUSE_ID = B.HOUSE_ID
);
COMMIT;

-- ------------------------------------------------------------
-- 6b. SOCIETY FEE - new SOCIETY_SETTING table (new table only)
--     No schema change is needed for the login roles: the
--     role rules live in app.py, APP_USER already has ROLE.
--     If ORA-00955 appears, the table already exists - skip it.
-- ------------------------------------------------------------
CREATE TABLE SOCIETY_SETTING
(
    SETTING_KEY VARCHAR2(50),

    SETTING_VALUE VARCHAR2(50) NOT NULL,

    UPDATED_AT DATE DEFAULT SYSDATE,

    UPDATED_BY VARCHAR2(50),

    CONSTRAINT PK_SOCIETY_SETTING
        PRIMARY KEY (SETTING_KEY)
);

-- Skipped automatically if the fee row already exists.
INSERT INTO SOCIETY_SETTING (SETTING_KEY, SETTING_VALUE, UPDATED_AT, UPDATED_BY)
SELECT 'FEE_PER_MARLA', '500', SYSDATE, 'admin'
FROM DUAL
WHERE NOT EXISTS (
    SELECT 1 FROM SOCIETY_SETTING WHERE SETTING_KEY = 'FEE_PER_MARLA'
);
COMMIT;
-- The admin can change this later on the Settings page.
-- Changing it affects NEW bills only, never existing bills.

-- ------------------------------------------------------------
-- 7. EXPENSES - new EXPENSE table (new table only, nothing dropped)
--    If ORA-00955 appears, the table already exists - skip it.
-- ------------------------------------------------------------
CREATE TABLE EXPENSE
(
    EXPENSE_ID NUMBER,

    EXPENSE_DATE DATE DEFAULT SYSDATE NOT NULL,

    CATEGORY VARCHAR2(50) NOT NULL,

    DESCRIPTION VARCHAR2(500) NOT NULL,

    AMOUNT NUMBER(10,2) NOT NULL,

    CONSTRAINT PK_EXPENSE
        PRIMARY KEY (EXPENSE_ID),

    CONSTRAINT CHK_EXPENSE_AMOUNT
        CHECK (AMOUNT > 0)
);

DECLARE
    v_exists NUMBER;
    v_next   NUMBER;
BEGIN
    SELECT COUNT(*) INTO v_exists FROM USER_SEQUENCES
    WHERE SEQUENCE_NAME = 'SEQ_EXPENSE_ID';
    IF v_exists = 0 THEN
        -- Start at 4: the three sample rows below use IDs 1-3.
        SELECT GREATEST(NVL(MAX(EXPENSE_ID), 0) + 1, 4)
        INTO v_next FROM EXPENSE;
        EXECUTE IMMEDIATE 'CREATE SEQUENCE SEQ_EXPENSE_ID START WITH '
            || v_next || ' INCREMENT BY 1 NOCACHE NOCYCLE';
    END IF;
END;
/
COMMIT;

-- Sample expenses (delete these three INSERTs if you do not want
-- sample data in the live database). Each is skipped if its ID exists.
INSERT INTO EXPENSE (EXPENSE_ID, EXPENSE_DATE, CATEGORY, DESCRIPTION, AMOUNT)
SELECT 1, TRUNC(SYSDATE) - 10, 'Maintenance', 'Repair of street lights in Block A', 12000
FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM EXPENSE WHERE EXPENSE_ID = 1);

INSERT INTO EXPENSE (EXPENSE_ID, EXPENSE_DATE, CATEGORY, DESCRIPTION, AMOUNT)
SELECT 2, TRUNC(SYSDATE) - 5, 'Cleaning', 'Monthly cleaning supplies for common areas', 8000
FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM EXPENSE WHERE EXPENSE_ID = 2);

INSERT INTO EXPENSE (EXPENSE_ID, EXPENSE_DATE, CATEGORY, DESCRIPTION, AMOUNT)
SELECT 3, TRUNC(SYSDATE) - 2, 'Security', 'CCTV camera repair at main gate', 15000
FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM EXPENSE WHERE EXPENSE_ID = 3);
COMMIT;

-- ------------------------------------------------------------
-- 8. HOUSE construction status
--    Old values:  COMPLETED, UNDER_CONSTRUCTION, RENOVATING
--    New values:  HOUSE,     UNDER_CONSTRUCTION, PLOT
--    COMPLETED -> HOUSE, RENOVATING -> UNDER_CONSTRUCTION.
--    Safe to re-run: the updates change nothing the second time.
-- ------------------------------------------------------------
ALTER TABLE HOUSE DROP CONSTRAINT CHK_HOUSE_CONSTRUCTION_STATUS;

UPDATE HOUSE SET CONSTRUCTION_STATUS = 'HOUSE'
WHERE CONSTRUCTION_STATUS = 'COMPLETED';

UPDATE HOUSE SET CONSTRUCTION_STATUS = 'UNDER_CONSTRUCTION'
WHERE CONSTRUCTION_STATUS = 'RENOVATING';
COMMIT;

ALTER TABLE HOUSE MODIFY CONSTRUCTION_STATUS DEFAULT 'HOUSE';

ALTER TABLE HOUSE ADD CONSTRAINT CHK_HOUSE_CONSTRUCTION_STATUS
    CHECK (CONSTRUCTION_STATUS IN ('HOUSE', 'UNDER_CONSTRUCTION', 'PLOT'));
COMMIT;

-- ------------------------------------------------------------
-- 9. VERIFY - run these and check the results
-- ------------------------------------------------------------
SELECT COLUMN_NAME, DATA_TYPE, DATA_LENGTH
FROM USER_TAB_COLUMNS
WHERE TABLE_NAME IN ('TENANT', 'VEHICLE', 'EMPLOYEE', 'APP_USER')
ORDER BY TABLE_NAME, COLUMN_ID;

SELECT SEQUENCE_NAME
FROM USER_SEQUENCES
WHERE SEQUENCE_NAME LIKE 'SEQ_%'
ORDER BY SEQUENCE_NAME;

SELECT USERNAME, FULL_NAME, ROLE, STATUS FROM APP_USER;

SELECT B.BILL_ID, B.HOUSE_ID, H.SIZE_IN_MARLA, B.TOTAL_AMOUNT, B.DUE_DATE
FROM MAINTENANCE_BILL B
JOIN HOUSE H ON H.HOUSE_ID = B.HOUSE_ID
ORDER BY B.BILL_ID;

SELECT DISTINCT SHIFT_TIMING FROM EMPLOYEE;

-- Construction status: only HOUSE / UNDER_CONSTRUCTION / PLOT may appear.
SELECT CONSTRUCTION_STATUS, COUNT(*) AS HOUSES
FROM HOUSE
GROUP BY CONSTRUCTION_STATUS;

-- The default must show 'HOUSE'.
SELECT DATA_DEFAULT
FROM USER_TAB_COLUMNS
WHERE TABLE_NAME = 'HOUSE' AND COLUMN_NAME = 'CONSTRUCTION_STATUS';

ALTER TABLE RESIDENT DROP CONSTRAINT UQ_RESIDENT_CNIC;

CREATE UNIQUE INDEX UQ_RESIDENT_ACTIVE_CNIC
ON RESIDENT (CASE WHEN MOVE_OUT_DATE IS NULL
                  THEN REPLACE(CNIC_NUMBER, '-', '') END);