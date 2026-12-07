-- Review results for patient-harm (services/results_store_service.py).
-- Idempotent: safe to run again. Run it with `python src/main_harm_review_cli.py db-setup`
-- or hand it to a DBA. The schema name [PatientHarm] is replaced by ResultsStore:Schema.
--
-- Purpose: every decision the engine makes about an item, with what it was based on, so a person
-- can act on it and anyone can later see why it was made.
--   ReviewRun     one per live review command: the settings, rubric, prompts and library in force.
--   ItemReview    one per item per run: the route and risk, the item as reviewed (text and sha256)
--                 and the complete ItemReview JSON.
--   ReviewClaim   one per claim: judged (status, citations, tool trace, reviewer ratings, route
--                 and the reasons) or not judged (and why).
--   ReviewDecision what a person decided about a review (append-only; see the table below).
--   ItemFinding   everything else found on the item: code dose / age / reference findings,
--                 reviewer omissions, blind answers, reviewer reports, harmful distractors,
--                 rejected claims and extraction problems. Failed steps are rows too.
-- RunId is the telemetry run id: join to [AiRun] / [AiInteraction] (on RunId, ItemId, ItemVersion)
-- for every model call behind a result. No foreign key to AiRun, because the telemetry sink can be
-- switched off independently.
-- Rows are only inserted, never updated (except ReviewRun's end columns): a re-review is a new run.
-- Retention: indefinite for now (2026-12-06).

IF SCHEMA_ID(N'PatientHarm') IS NULL EXEC(N'CREATE SCHEMA [PatientHarm]');
GO

IF OBJECT_ID(N'[PatientHarm].[ReviewRun]', N'U') IS NULL
CREATE TABLE [PatientHarm].[ReviewRun] (
    RunId            UNIQUEIDENTIFIER NOT NULL CONSTRAINT PK_ReviewRun PRIMARY KEY,
    Command          NVARCHAR(100)    NOT NULL,
    Arguments        NVARCHAR(4000)   NULL,
    StartedAtUtc     DATETIME2(3)     NOT NULL,
    EndedAtUtc       DATETIME2(3)     NULL,
    Status           NVARCHAR(20)     NOT NULL,   -- running | ok | failed | error
    ExitCode         INT              NULL,
    HostName         NVARCHAR(256)    NULL,
    GitCommit        NVARCHAR(40)     NULL,
    EnvironmentName  NVARCHAR(50)     NULL,
    LibraryVersion   NVARCHAR(100)    NULL,
    LibraryAsOf      NVARCHAR(30)     NULL,
    RubricSha256     CHAR(64)         NULL,
    RubricJson       NVARCHAR(MAX)    NULL,       -- the rubric as it was (a committee draft that changes)
    PromptsJson      NVARCHAR(MAX)    NULL,       -- {name: {sha256, text}} for every system prompt
    ConfigJson       NVARCHAR(MAX)    NULL,       -- merged config, secrets masked
    ItemsSaved       INT              NULL,
    ItemsUnsaved     INT              NULL,       -- reviews that could not be written (kept as files)
    CreatedAtUtc     DATETIME2(3)     NOT NULL CONSTRAINT DF_ReviewRun_Created DEFAULT SYSUTCDATETIME()
);
GO

IF OBJECT_ID(N'[PatientHarm].[ItemReview]', N'U') IS NULL
CREATE TABLE [PatientHarm].[ItemReview] (
    ItemReviewId          UNIQUEIDENTIFIER NOT NULL CONSTRAINT PK_ItemReview PRIMARY KEY,
    RunId                 UNIQUEIDENTIFIER NOT NULL CONSTRAINT FK_ItemReview_ReviewRun
                              REFERENCES [PatientHarm].[ReviewRun] (RunId),
    ItemId                NVARCHAR(50)     NOT NULL,
    ItemVersion           INT              NOT NULL,
    ItemSha256            CHAR(64)         NOT NULL, -- of the item JSON as reviewed
    ItemJson              NVARCHAR(MAX)    NULL,     -- the item as reviewed
    Route                 NVARCHAR(40)     NOT NULL, -- urgent_physician | standard_sme | content_specialist | logged_with_sampled_audit
    Risk                  INT              NULL,     -- worst known severity; NULL = not rated, never "safe"
    ReasonsJson           NVARCHAR(MAX)    NULL,
    LibraryVersion        NVARCHAR(100)    NULL,
    ClaimSetStatus        NVARCHAR(20)     NULL,
    ClaimCount            INT              NOT NULL,
    JudgedCount           INT              NOT NULL,
    UncheckedCount        INT              NOT NULL,
    FailedStepCount       INT              NOT NULL, -- failed extraction, judgements, blind answers, reviewer reports
    HarmfulDistractorCount INT             NOT NULL,
    ReviewJson            NVARCHAR(MAX)    NOT NULL, -- the complete ItemReview, exactly as routed
    ReviewSha256          CHAR(64)         NOT NULL,
    ReviewedAtUtc         DATETIME2(3)     NOT NULL,
    CreatedAtUtc          DATETIME2(3)     NOT NULL CONSTRAINT DF_ItemReview_Created DEFAULT SYSUTCDATETIME()
);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_ItemReview_Item' AND object_id = OBJECT_ID(N'[PatientHarm].[ItemReview]'))
    CREATE INDEX IX_ItemReview_Item ON [PatientHarm].[ItemReview] (ItemId, ItemVersion, ReviewedAtUtc);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_ItemReview_Route' AND object_id = OBJECT_ID(N'[PatientHarm].[ItemReview]'))
    CREATE INDEX IX_ItemReview_Route ON [PatientHarm].[ItemReview] (Route, Risk, ReviewedAtUtc);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_ItemReview_Run' AND object_id = OBJECT_ID(N'[PatientHarm].[ItemReview]'))
    CREATE INDEX IX_ItemReview_Run ON [PatientHarm].[ItemReview] (RunId);
GO

IF OBJECT_ID(N'[PatientHarm].[ReviewClaim]', N'U') IS NULL
CREATE TABLE [PatientHarm].[ReviewClaim] (
    ItemReviewId           UNIQUEIDENTIFIER NOT NULL CONSTRAINT FK_ReviewClaim_ItemReview
                               REFERENCES [PatientHarm].[ItemReview] (ItemReviewId),
    ClaimId                NVARCHAR(100)    NOT NULL,
    Part                   NVARCHAR(20)     NOT NULL,  -- stem | key | distractor | rationale
    OptionLetter           NVARCHAR(5)      NULL,
    Role                   NVARCHAR(30)     NULL,      -- presented_as_correct | presented_as_wrong
    Kind                   NVARCHAR(30)     NULL,      -- assertion | scenario
    Topic                  NVARCHAR(30)     NULL,
    Proposition            NVARCHAR(MAX)    NULL,
    Quote                  NVARCHAR(MAX)    NULL,
    Judged                 BIT              NOT NULL,
    UncheckedReason        NVARCHAR(400)    NULL,
    JudgementOutcome       NVARCHAR(20)     NULL,      -- verified | needs_review | failed
    EvidenceStatus         NVARCHAR(20)     NULL,      -- about the proposition, as the judge said it
    ItemStatus             NVARCHAR(20)     NULL,      -- what that means for the item, given the role
    Severity               INT              NULL,      -- worst of code floor and every reviewer
    Route                  NVARCHAR(40)     NULL,      -- NULL only for claims not judged
    ReasonsJson            NVARCHAR(MAX)    NULL,
    HighRiskSignalsJson    NVARCHAR(MAX)    NULL,
    ReviewerSeveritiesJson NVARCHAR(MAX)    NULL,
    ReviewerGap            INT              NULL,
    ReviewersAgree         BIT              NULL,
    JudgeExplanation       NVARCHAR(MAX)    NULL,
    CitationsJson          NVARCHAR(MAX)    NULL,      -- each with the word-for-word check result
    CurrencyFlagsJson      NVARCHAR(MAX)    NULL,
    JudgeProblemsJson      NVARCHAR(MAX)    NULL,
    ToolCallsJson          NVARCHAR(MAX)    NULL,      -- the judge's tool trace
    CONSTRAINT PK_ReviewClaim PRIMARY KEY (ItemReviewId, ClaimId)
);
GO

IF OBJECT_ID(N'[PatientHarm].[ItemFinding]', N'U') IS NULL
CREATE TABLE [PatientHarm].[ItemFinding] (
    FindingId      BIGINT IDENTITY(1, 1) NOT NULL CONSTRAINT PK_ItemFinding PRIMARY KEY,
    ItemReviewId   UNIQUEIDENTIFIER NOT NULL CONSTRAINT FK_ItemFinding_ItemReview
                       REFERENCES [PatientHarm].[ItemReview] (ItemReviewId),
    FindingType    NVARCHAR(30)     NOT NULL,  -- dose | restriction | reference | omission | blind_answer |
                                               -- reviewer_report | harmful_distractor | rejected_claim | claim_set_problem
    Source         NVARCHAR(100)    NOT NULL,  -- code check name, or the reviewer slot / model
    Outcome        NVARCHAR(20)     NULL,      -- ok | failed, for model steps
    Part           NVARCHAR(20)     NULL,
    OptionLetter   NVARCHAR(5)      NULL,
    Severity       INT              NULL,
    Summary        NVARCHAR(1000)   NULL,
    DetailJson     NVARCHAR(MAX)    NOT NULL   -- the complete finding record
);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_ItemFinding_Review' AND object_id = OBJECT_ID(N'[PatientHarm].[ItemFinding]'))
    CREATE INDEX IX_ItemFinding_Review ON [PatientHarm].[ItemFinding] (ItemReviewId, FindingType);
GO

-- ReviewDecision: what a person decided about a stored review (step 4f). Append-only: a correction
-- is a new row whose SupersedesDecisionId names the one it corrects, and the latest stands. The
-- review's and item's hashes are copied in, so the record shows exactly which version the person
-- saw. RecordedBy* are captured by the app and the database, not typed by the person.
IF OBJECT_ID(N'[PatientHarm].[ReviewDecision]', N'U') IS NULL
CREATE TABLE [PatientHarm].[ReviewDecision] (
    DecisionId           UNIQUEIDENTIFIER NOT NULL CONSTRAINT PK_ReviewDecision PRIMARY KEY,
    ItemReviewId         UNIQUEIDENTIFIER NOT NULL CONSTRAINT FK_ReviewDecision_ItemReview
                             REFERENCES [PatientHarm].[ItemReview] (ItemReviewId),
    ItemId               NVARCHAR(50)     NOT NULL,
    ItemVersion          INT              NOT NULL,
    ClaimId              NVARCHAR(100)    NULL,      -- NULL: about the whole review
    FindingId            BIGINT           NULL CONSTRAINT FK_ReviewDecision_ItemFinding
                             REFERENCES [PatientHarm].[ItemFinding] (FindingId),
    Verdict              NVARCHAR(30)     NOT NULL,  -- agree | partly_agree | disagree | unable_to_decide
    Action               NVARCHAR(30)     NOT NULL,  -- revise_item | retire_item | keep_item | escalate | more_information | none
    Severity             INT              NULL,      -- the person's own severity (0-4)
    Rationale            NVARCHAR(MAX)    NOT NULL,
    EvidenceJson         NVARCHAR(MAX)    NULL,
    DecidedBy            NVARCHAR(200)    NOT NULL,
    DecidedByRole        NVARCHAR(30)     NOT NULL,  -- physician | sme | content_specialist | other
    EngineRoute          NVARCHAR(40)     NOT NULL,  -- the review's route when decided
    EngineRisk           INT              NULL,
    ReviewSha256         CHAR(64)         NOT NULL,  -- the review the person saw
    ItemSha256           CHAR(64)         NOT NULL,
    SupersedesDecisionId UNIQUEIDENTIFIER NULL CONSTRAINT FK_ReviewDecision_Supersedes
                             REFERENCES [PatientHarm].[ReviewDecision] (DecisionId),
    RubricSha256         CHAR(64)         NULL,      -- the decision rules in force
    DecidedAtUtc         DATETIME2(3)     NOT NULL,
    RecordedByOsUser     NVARCHAR(200)    NULL,
    RecordedByHost       NVARCHAR(256)    NULL,
    RecordedByDbLogin    NVARCHAR(256)    NOT NULL CONSTRAINT DF_ReviewDecision_DbLogin DEFAULT SUSER_SNAME(),
    GitCommit            NVARCHAR(40)     NULL,
    RecordedVia          NVARCHAR(20)     NULL,      -- cli | web
    ClientAddress        NVARCHAR(64)     NULL,      -- web: the browser's address as the server saw it
    ClientUserAgent      NVARCHAR(400)    NULL,      -- web: the browser
    CreatedAtUtc         DATETIME2(3)     NOT NULL CONSTRAINT DF_ReviewDecision_Created DEFAULT SYSUTCDATETIME()
);
GO

-- Added with the web UI (step 4g); tables created before it get the columns here.
IF COL_LENGTH(N'[PatientHarm].[ReviewDecision]', N'RecordedVia') IS NULL
    ALTER TABLE [PatientHarm].[ReviewDecision] ADD RecordedVia NVARCHAR(20) NULL;
GO
IF COL_LENGTH(N'[PatientHarm].[ReviewDecision]', N'ClientAddress') IS NULL
    ALTER TABLE [PatientHarm].[ReviewDecision] ADD ClientAddress NVARCHAR(64) NULL;
GO
IF COL_LENGTH(N'[PatientHarm].[ReviewDecision]', N'ClientUserAgent') IS NULL
    ALTER TABLE [PatientHarm].[ReviewDecision] ADD ClientUserAgent NVARCHAR(400) NULL;
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_ReviewDecision_Review' AND object_id = OBJECT_ID(N'[PatientHarm].[ReviewDecision]'))
    CREATE INDEX IX_ReviewDecision_Review ON [PatientHarm].[ReviewDecision] (ItemReviewId, DecidedAtUtc);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_ReviewDecision_Item' AND object_id = OBJECT_ID(N'[PatientHarm].[ReviewDecision]'))
    CREATE INDEX IX_ReviewDecision_Item ON [PatientHarm].[ReviewDecision] (ItemId, ItemVersion, DecidedAtUtc);
GO
