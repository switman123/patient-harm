-- AI interaction telemetry for patient-harm (utils/telemetry.py, services/telemetry_sql_service.py).
-- Idempotent: safe to run again. Run it with `python src/main_harm_review_cli.py telemetry-setup`
-- or hand it to a DBA. The schema name [PatientHarm] is replaced by Telemetry:SqlServer:Schema.
--
-- One AiRun per CLI command; one AiInteraction per model call, tool-loop turn or web search
-- (failed ones included); one AiToolCall per tool the model called in a turn.
-- Content columns (RequestJson, ResponseJson, InputJson, OutputJson) hold exam item text and
-- are NULL when Telemetry:SqlServer:StoreContent is false. Retention is a database policy
-- (not applied by the app); currently indefinite (2026-12-06), may change with exam security.

IF SCHEMA_ID(N'PatientHarm') IS NULL EXEC(N'CREATE SCHEMA [PatientHarm]');
GO

IF OBJECT_ID(N'[PatientHarm].[AiRun]', N'U') IS NULL
CREATE TABLE [PatientHarm].[AiRun] (
    RunId            UNIQUEIDENTIFIER NOT NULL CONSTRAINT PK_AiRun PRIMARY KEY,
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
    InteractionCount INT              NULL,
    FailedCount      INT              NULL,
    InputTokens      BIGINT           NULL,
    OutputTokens     BIGINT           NULL,
    CostUsd          DECIMAL(12, 6)   NULL
);
GO

IF OBJECT_ID(N'[PatientHarm].[AiInteraction]', N'U') IS NULL
CREATE TABLE [PatientHarm].[AiInteraction] (
    InteractionId   UNIQUEIDENTIFIER NOT NULL CONSTRAINT PK_AiInteraction PRIMARY KEY,
    RunId           UNIQUEIDENTIFIER NULL CONSTRAINT FK_AiInteraction_AiRun REFERENCES [PatientHarm].[AiRun] (RunId),
    Kind            NVARCHAR(30)     NOT NULL,   -- model_call | tool_loop_turn | tool_loop | web_search
    Agent           NVARCHAR(100)    NOT NULL,
    Provider        NVARCHAR(50)     NOT NULL,
    RequestedModel  NVARCHAR(200)    NULL,
    ServedModel     NVARCHAR(200)    NULL,
    Effort          NVARCHAR(20)     NULL,
    MaxTokens       INT              NULL,
    ItemId          NVARCHAR(50)     NULL,
    ItemVersion     INT              NULL,
    ClaimId         NVARCHAR(100)    NULL,
    LoopId          UNIQUEIDENTIFIER NULL,       -- groups the turns of one tool loop
    Turn            INT              NULL,
    StartedAtUtc    DATETIME2(3)     NOT NULL,
    LatencyMs       FLOAT            NULL,
    InputTokens     INT              NULL,
    OutputTokens    INT              NULL,
    CostUsd         DECIMAL(12, 6)   NULL,
    StopReason      NVARCHAR(20)     NULL,       -- ok | refusal | max_tokens | error
    Status          NVARCHAR(10)     NOT NULL,   -- ok | failed
    ErrorType       NVARCHAR(200)    NULL,
    ErrorMessage    NVARCHAR(4000)   NULL,
    PromptSha256    CHAR(64)         NULL,
    UserSha256      CHAR(64)         NULL,
    RequestJson     NVARCHAR(MAX)    NULL,
    ResponseJson    NVARCHAR(MAX)    NULL,
    CreatedAtUtc    DATETIME2(3)     NOT NULL CONSTRAINT DF_AiInteraction_Created DEFAULT SYSUTCDATETIME()
);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_AiInteraction_Run' AND object_id = OBJECT_ID(N'[PatientHarm].[AiInteraction]'))
    CREATE INDEX IX_AiInteraction_Run ON [PatientHarm].[AiInteraction] (RunId, StartedAtUtc);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_AiInteraction_Item' AND object_id = OBJECT_ID(N'[PatientHarm].[AiInteraction]'))
    CREATE INDEX IX_AiInteraction_Item ON [PatientHarm].[AiInteraction] (ItemId, ItemVersion, ClaimId);
GO

IF OBJECT_ID(N'[PatientHarm].[AiToolCall]', N'U') IS NULL
CREATE TABLE [PatientHarm].[AiToolCall] (
    ToolCallId      BIGINT IDENTITY(1, 1) NOT NULL CONSTRAINT PK_AiToolCall PRIMARY KEY,
    InteractionId   UNIQUEIDENTIFIER NOT NULL CONSTRAINT FK_AiToolCall_AiInteraction
                        REFERENCES [PatientHarm].[AiInteraction] (InteractionId),
    Sequence        INT              NOT NULL,
    ToolUseId       NVARCHAR(100)    NULL,
    ToolName        NVARCHAR(100)    NOT NULL,
    IsError         BIT              NOT NULL,
    StartedAtUtc    DATETIME2(3)     NOT NULL,
    LatencyMs       FLOAT            NULL,
    InputJson       NVARCHAR(MAX)    NULL,
    OutputJson      NVARCHAR(MAX)    NULL
);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_AiToolCall_Interaction' AND object_id = OBJECT_ID(N'[PatientHarm].[AiToolCall]'))
    CREATE INDEX IX_AiToolCall_Interaction ON [PatientHarm].[AiToolCall] (InteractionId, Sequence);
GO
