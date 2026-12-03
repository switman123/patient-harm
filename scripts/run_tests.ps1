# Runs the offline test suite (fake clients, no API calls) in the project's conda env.
# Works whether or not the env is activated.
# Usage: scripts\run_tests.ps1 [extra pytest args]
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    conda run -n patient-harm --no-capture-output python -m pytest tests -v @args
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
