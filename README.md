# patient-harm

A prototype that checks exam items and candidate comments for potential patient harm.
It tests a design. It is **not validated** and must not be used on real content.

All drugs, guidance and items under `data/synthetic/` are invented.

## Setup
    conda env create -f environment.yml
    conda run -n patient-harm pip install -r requirements.txt
    conda run -n patient-harm pytest

If `pip install` fails on this machine (certificate or "connection broken" errors), use conda instead:

    CONDA_SSL_VERIFY=truststore conda install -n patient-harm -c conda-forge anthropic mcp python-dotenv pytest
