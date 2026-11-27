# Opens an SSH tunnel from local 127.0.0.1:5433 -> GCP VM 127.0.0.1:5432 (cloud-postgres-1)
# so Sunday Desktop / local backend shares the exact same live Postgres memory database as mobile.
$ErrorActionPreference = "Stop"

$KeyPath = Join-Path $env:USERPROFILE ".ssh\sunday_gcp"
$VmHost = "sunday-gcp@34.131.89.215"
$LocalPort = 5433

$pgPass = (ssh -i $KeyPath -o BatchMode=yes $VmHost "grep '^POSTGRES_PASSWORD=' /opt/sunday/deploy/cloud/.env | cut -d= -f2-").Trim()
$dbUrl = "postgresql+asyncpg://sunday:$pgPass@127.0.0.1:$LocalPort/sunday"

Write-Host "Starting SSH tunnel 127.0.0.1:$LocalPort -> $VmHost:127.0.0.1:5432..."
Write-Host "In another shell (or Sunday Desktop backend), set SUNDAY_DATABASE_URL to the tunneled Postgres URL and keep this window open."
ssh -i $KeyPath -N -L "127.0.0.1:${LocalPort}:127.0.0.1:5432" $VmHost
