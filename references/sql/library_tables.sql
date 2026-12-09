-- Library intake for patient-harm (build step 7c): sources the items cite, fetched and kept with
-- their provenance (services/source_store_service.py, pipelines/pipeline_library_intake.py).
-- Idempotent: safe to run again. Run it with `python src/main_harm_review_cli.py db-setup`
-- or hand it to a DBA. The schema name [PatientHarm] is replaced by the configured schema.
--
-- Both tables are append-only. SourceDocument has one row per fetch of a source (a refetch adds a
-- row; the latest row per SourceKey is current). ItemSourceLink has one row per citation of an
-- item per intake run (the latest run's rows per item are current).
-- Fetched sources are uncurated: AuthorityLevel 6 and CurationStatus 'uncurated' until a curator
-- decides; the judge may cite them, but a claim resting only on them goes to a person.

IF SCHEMA_ID(N'PatientHarm') IS NULL EXEC(N'CREATE SCHEMA [PatientHarm]');
GO

IF OBJECT_ID(N'[PatientHarm].[SourceDocument]', N'U') IS NULL
CREATE TABLE [PatientHarm].[SourceDocument] (
    SourceDocumentId     UNIQUEIDENTIFIER NOT NULL CONSTRAINT PK_SourceDocument PRIMARY KEY,
    SourceKey            NVARCHAR(400)    NOT NULL,   -- pmid:N | pmc:PMCN | nbk:NBKN | doi:... | url:...
    Kind                 NVARCHAR(30)     NOT NULL,   -- schemas/item_source_schema.py SourceKind
    Pmid                 NVARCHAR(20)     NULL,
    Pmcid                NVARCHAR(20)     NULL,
    Doi                  NVARCHAR(300)    NULL,
    Url                  NVARCHAR(2000)   NULL,
    Title                NVARCHAR(2000)   NULL,
    Journal              NVARCHAR(500)    NULL,
    PublishedYear        INT              NULL,
    PublicationTypesJson NVARCHAR(MAX)    NULL,       -- PubMed publication types, e.g. "Practice Guideline"
    FetchStatus          NVARCHAR(20)     NOT NULL,   -- ok | partial | not_found | failed (partial includes
                                                      -- unconfirmed search matches and retracted articles)
    FetchProblem         NVARCHAR(2000)   NULL,
    TextKind             NVARCHAR(20)     NULL,       -- full_text | abstract | page | none
    [Text]               NVARCHAR(MAX)    NULL,
    TextSha256           CHAR(64)         NULL,
    TextChars            INT              NULL,
    License              NVARCHAR(1000)   NULL,
    AuthorityLevel       INT              NOT NULL,   -- rubric authority_levels; 6 until a curator assigns one
    CurationStatus       NVARCHAR(20)     NOT NULL,   -- uncurated | approved | rejected
    RetrievedFrom        NVARCHAR(2000)   NULL,       -- the request (never an API key)
    RetrievedAtUtc       DATETIME2(3)     NOT NULL,
    RunId                UNIQUEIDENTIFIER NULL,       -- the telemetry run that fetched it
    CreatedAtUtc         DATETIME2(3)     NOT NULL CONSTRAINT DF_SourceDocument_Created DEFAULT SYSUTCDATETIME(),
    RetryNextRun         BIT              NOT NULL CONSTRAINT DF_SourceDocument_Retry DEFAULT 0,  -- partial because a request failed
    SameSourceAs         NVARCHAR(400)    NULL        -- SourceKey of another source in the run that is the same article or page
);
GO

-- Columns added after the table was first created (step 7c-1 review).
IF COL_LENGTH(N'[PatientHarm].[SourceDocument]', N'RetryNextRun') IS NULL
    ALTER TABLE [PatientHarm].[SourceDocument] ADD RetryNextRun BIT NOT NULL CONSTRAINT DF_SourceDocument_Retry DEFAULT 0;
GO
IF COL_LENGTH(N'[PatientHarm].[SourceDocument]', N'SameSourceAs') IS NULL
    ALTER TABLE [PatientHarm].[SourceDocument] ADD SameSourceAs NVARCHAR(400) NULL;
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_SourceDocument_Key' AND object_id = OBJECT_ID(N'[PatientHarm].[SourceDocument]'))
    CREATE INDEX IX_SourceDocument_Key ON [PatientHarm].[SourceDocument] (SourceKey, RetrievedAtUtc);
GO

IF OBJECT_ID(N'[PatientHarm].[ItemSourceLink]', N'U') IS NULL
CREATE TABLE [PatientHarm].[ItemSourceLink] (
    ItemSourceLinkId     BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT PK_ItemSourceLink PRIMARY KEY,
    ItemId               NVARCHAR(50)     NOT NULL,
    ItemVersion          INT              NOT NULL,
    Seq                  INT              NOT NULL,   -- citation order within the item
    SourceKey            NVARCHAR(400)    NOT NULL,
    Kind                 NVARCHAR(30)     NOT NULL,
    [Plan]               NVARCHAR(20)     NOT NULL,   -- fetch | find | curator
    Why                  NVARCHAR(1000)   NOT NULL,
    CitationText         NVARCHAR(MAX)    NOT NULL,
    RunId                UNIQUEIDENTIFIER NULL,
    LinkedAtUtc          DATETIME2(3)     NOT NULL
);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_ItemSourceLink_Item' AND object_id = OBJECT_ID(N'[PatientHarm].[ItemSourceLink]'))
    CREATE INDEX IX_ItemSourceLink_Item ON [PatientHarm].[ItemSourceLink] (ItemId, ItemVersion, LinkedAtUtc);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_ItemSourceLink_Source' AND object_id = OBJECT_ID(N'[PatientHarm].[ItemSourceLink]'))
    CREATE INDEX IX_ItemSourceLink_Source ON [PatientHarm].[ItemSourceLink] (SourceKey);
GO
