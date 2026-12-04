# Starts the Agentic RAG demo console at http://localhost:8501
#
# Usage (from the repository folder):
#   .\start_console.ps1
#   .\start_console.ps1 -ApiUrl "https://<api-id>.execute-api.ap-south-1.amazonaws.com"
#
# AWS access uses the credentials already set up on this computer
# (aws configure, or $env:AWS_PROFILE). Nothing secret is sent to the browser.
param(
    [string]$ApiUrl = $env:API_URL,
    [string]$Bucket = $(if ($env:BUCKET_NAME) { $env:BUCKET_NAME } else { "kamalesh-agentic-rag-kb-992382391792-mumbai" }),
    [string]$Region = $(if ($env:AWS_REGION) { $env:AWS_REGION } else { "ap-south-1" })
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path ".venv")) {
    Write-Host "First run: creating .venv and installing dependencies..." -ForegroundColor Cyan
    python -m venv .venv
    .\.venv\Scripts\python -m pip install --quiet --upgrade pip
    .\.venv\Scripts\python -m pip install --quiet -r webapp\requirements.txt
}

$env:API_URL = $ApiUrl
$env:BUCKET_NAME = $Bucket
$env:AWS_REGION = $Region
# --server.address localhost: only this computer can open the console.
.\.venv\Scripts\python -m streamlit run webapp\app.py --server.address localhost
