# Run from a Windows session authorized for the existing PostgreSQL service and the new D: directory.
# psql uses the caller's configured, non-interactive authentication. Supply no secret on this command line.
[CmdletBinding()]
param([switch]$CheckOnly, [string]$DatabaseRole)
$ErrorActionPreference = 'Stop'
$root = 'D:\Projects\polymarket\shared-sports-pilot'
$tablespace = Join-Path $root 'tablespace'
$encoding = New-Object System.Text.UTF8Encoding($false)
$db = 'pm_shared_sports_pilot'
function Assert-PlainDirectory([string]$dir) {
    $entry = Get-Item -LiteralPath $dir
    if (!$entry.PSIsContainer -or ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Expected an ordinary directory in the pilot tree.'
    }
}
function FileDigest([string]$path) {
    return (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash.ToLowerInvariant()
}
function BytesDigest([byte[]]$data) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try {return [BitConverter]::ToString($sha.ComputeHash($data)).Replace('-','').ToLowerInvariant()}
    finally {$sha.Dispose()}
}
function Resolve-ServiceSid([string]$Account) {
    $name = $Account.Trim()
    switch -Regex ($name) {
        '^(?:NT AUTHORITY\\)?(?:LocalSystem|SYSTEM)$' {return [Security.Principal.SecurityIdentifier]::new('S-1-5-18')}
        '^(?:NT AUTHORITY\\)?Local ?Service$' {return [Security.Principal.SecurityIdentifier]::new('S-1-5-19')}
        '^(?:NT AUTHORITY\\)?Network ?Service$' {return [Security.Principal.SecurityIdentifier]::new('S-1-5-20')}
    }
    if ($name.StartsWith('.\')) {$name = $env:COMPUTERNAME + $name.Substring(1)}
    try {return [Security.Principal.NTAccount]::new($name).Translate([Security.Principal.SecurityIdentifier])}
    catch {throw 'PostgreSQL service account could not be resolved for the new tablespace ACL.'}
}
function Read-CenterTime($Value) {
    if ($Value -isnot [string] -or $Value -cnotmatch '^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,7})?(?:Z|[+-]\d{2}:\d{2})$') {
        throw 'Missing or invalid center timestamp in the reader manifest.'
    }
    return [DateTimeOffset]::Parse($Value, [Globalization.CultureInfo]::InvariantCulture)
}
function Read-PilotExport($Envelope, [string]$Role, [string]$ExpectedSha, [int]$ExpectedBytes, [Text.Encoding]$Encoding) {
    if ($Envelope.body_b64 -isnot [string] -or $Envelope.manifest_b64 -isnot [string]) {
        throw "$Role export is missing encoded payload or manifest bytes."
    }
    $bodyBytes = [Convert]::FromBase64String($Envelope.body_b64)
    $manifestBytes = [Convert]::FromBase64String($Envelope.manifest_b64)
    $manifest = $Encoding.GetString($manifestBytes) | ConvertFrom-Json
    $digest = BytesDigest $bodyBytes
    if ($digest -cne $ExpectedSha -or $bodyBytes.Length -ne $ExpectedBytes -or
        -not [object]::Equals($manifest.sha256, $digest) -or -not [object]::Equals($manifest.bytes, $bodyBytes.Length)) {
        throw "$Role payload or manifest differs from the registered bytes."
    }
    $received = Read-CenterTime $manifest.center_received_at
    $read = Read-CenterTime $manifest.center_read_at
    if ($read -lt $received) {throw "$Role center read precedes receipt."}
    return [PSCustomObject]@{BodyBytes=$bodyBytes;ManifestBytes=$manifestBytes;Manifest=$manifest}
}
function Assert-SamePublication($Alpha, $Peer, [string]$ExpectedPublicationId, [string]$ExpectedReceiptId) {
    # Each read has its own statement_timestamp(). The publication fields describe one stable batch.
    $fields = @('publication_id','publisher_project','publisher_receipt_id','source_family','season','path','license',
        'upstream_commit','sha256','bytes','source_published_at','publisher_received_at','center_received_at',
        'supersedes_publication_id')
    foreach ($field in $fields) {
        $left = $Alpha.Manifest.PSObject.Properties[$field]
        $right = $Peer.Manifest.PSObject.Properties[$field]
        if ($null -eq $left -or $null -eq $right -or $left.Name -cne $field -or $right.Name -cne $field -or
            -not [object]::Equals($left.Value, $right.Value)) {
            throw "Independent reader manifests disagree or omit required field: $field"
        }
    }
    if (-not [object]::Equals($Alpha.Manifest.publication_id, $ExpectedPublicationId) -or
        -not [object]::Equals($Alpha.Manifest.publisher_receipt_id, $ExpectedReceiptId)) {
        throw 'Independent reader manifests do not match the registered observation.'
    }
}
function Invoke-Sql([string]$phase, [string]$database, [string[]]$options, [string]$inputLine) {
    $clientArgs = @('-X','-w','-qAt','-h','localhost','-p',$pgPort,'-d',$database,'-v','ON_ERROR_STOP=1') + $options
    if ($DatabaseRole) {$clientArgs = @('-U',$DatabaseRole) + $clientArgs}
    if ($inputLine) {$out = $inputLine | & $psql @clientArgs 2>$null}
    else {$out = & $psql @clientArgs 2>$null}
    if ($LASTEXITCODE -ne 0) {throw "PostgreSQL step failed: $phase. Review this step in the authorized DBA console."}
    return $out
}
function Write-New([string]$path, [byte[]]$content) {
    $stream = [IO.File]::Open($path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    try {$stream.Write($content,0,$content.Length)} finally {$stream.Dispose()}
}
if ((Split-Path -Leaf $PSScriptRoot) -notmatch '^center(?:-v2)?$' -or
    [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot)) -ine [IO.Path]::GetFullPath($root)) {
    throw 'Run the pilot package in its registered center directory.'
}
foreach ($folder in @('D:\Projects','D:\Projects\polymarket',$root,$PSScriptRoot,(Join-Path $root 'publisher'))) {
    Assert-PlainDirectory $folder
}
$publisher = Join-Path $root 'publisher'
$pins = [ordered]@{
    'en.1.json'='8d09f0f9846981626cdfec48903e1f21e7c79aabe6f92535c9e092e8e79b808b'
    'manifest.json'='77a8bcfd333a8dacb30f3f021bb3e9d35102c34f350c873e53f2ec5c83dada46'
    'source-evidence.json'='cfcd69b2596f45637ced20185dca54a6be79df4f0d3edbb4fc8d950ca8df9be4'
    'producer-observation-locator.json'='3327e7c889b33d335f47ee85af497b44f3e53724aa61cb50e0aed824c9985a52'
}
foreach ($name in $pins.Keys) {
    if ((FileDigest (Join-Path $publisher $name)) -cne $pins[$name]) {throw 'Publisher file digest mismatch.'}
}
$raw = [IO.File]::ReadAllBytes((Join-Path $publisher 'en.1.json'))
$source = [IO.File]::ReadAllText((Join-Path $publisher 'producer-observation-locator.json')) | ConvertFrom-Json
$key = $source.existing_scoped_unique_key
$fields = @($source.producer_project,$source.database_kind,$source.table,$key.source,$key.observed_at,$key.sha256,$key.metadata_text_as_stored)
$identity = [string]::Join([string][char]0, [string[]]$fields)
$receipt = 'observations/v1/' + (BytesDigest ($encoding.GetBytes($identity)))
if ($receipt -cne 'observations/v1/31a80197dfd1804302b7f801cef457a00437fbea51bcdb8019e4c238b49a5a32' -or $raw.Length -ne 116149) {
    throw 'Publisher observation identity mismatch.'
}

$services = @(Get-CimInstance Win32_Service | Where-Object { $_.Name -match 'postgres' -and $_.State -eq 'Running' })
if ($services.Count -ne 1) {throw 'Expected one running PostgreSQL Windows service.'}
$service = $services[0]
$exe = [regex]::Match($service.PathName,'(?i)^\s*"?(.+?\.exe)"?(?:\s|$)').Groups[1].Value
$config = [regex]::Match($service.PathName,'(?i)(?:^|\s)-D\s+(?:"([^"]+)"|(\S+))')
if (!$config.Success -or !$exe) {throw 'Could not establish the registered local service data directory.'}
$pgData = if ($config.Groups[1].Success) {$config.Groups[1].Value} else {$config.Groups[2].Value}
$bin = Split-Path $exe
$psql = Join-Path $bin 'psql.exe'
$pgPort = ((& (Join-Path $bin 'postgres.exe') -D $pgData -C port 2>$null) | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or $pgPort -notmatch '^\d{1,5}$') {throw 'Could not identify the registered PostgreSQL service.'}
# Authenticate and verify the local instance before any filesystem or SQL mutation.
$probe = "SELECT json_build_object('dir',current_setting('data_directory'),'admin',(SELECT rolsuper FROM pg_roles WHERE rolname=current_user),'ts',EXISTS(SELECT FROM pg_tablespace WHERE spcname='pm_shared_sports_pilot_ts'),'marked',EXISTS(SELECT FROM pg_tablespace WHERE spcname='pm_shared_sports_pilot_ts' AND shobj_description(oid,'pg_tablespace')='Shared sports OpenFootball pilot, managed objects v1'))"
$profile = (Invoke-Sql 'DBA preflight' 'postgres' @('-c',$probe)) | ConvertFrom-Json
if (!$profile.admin -or [IO.Path]::GetFullPath($pgData) -ine [IO.Path]::GetFullPath($profile.dir)) {
    throw 'The authenticated session must be the DBA on the selected service.'
}
if ($profile.ts -and !$profile.marked) {throw 'An unmarked tablespace already uses the pilot name.'}
if ($CheckOnly) {Write-Output 'Source pins and DBA preflight verified.'; return}
if (!$profile.ts) {
    $null = [IO.Directory]::CreateDirectory($tablespace)
    Assert-PlainDirectory $tablespace
    if (@(Get-ChildItem -LiteralPath $tablespace -Force).Count -ne 0) {throw 'New tablespace directory must be empty.'}
    $sid = Resolve-ServiceSid ([string]$service.StartName)
    $access = Get-Acl -LiteralPath $tablespace
    $rule = New-Object System.Security.AccessControl.FileSystemAccessRule($sid,'Modify','ContainerInherit,ObjectInherit','None','Allow')
    $access.AddAccessRule($rule)
    Set-Acl -LiteralPath $tablespace -AclObject $access
} else {Assert-PlainDirectory $tablespace}
$common = @('-v',"expected_pgdata=$pgData")
$null = Invoke-Sql 'provision marked cluster objects' 'postgres' ($common + @('-v',"pilot_dir=$tablespace",'-f',(Join-Path $PSScriptRoot 'provision.psql')))
$null = Invoke-Sql 'install restricted schema' $db ($common + @('-f',(Join-Path $PSScriptRoot 'install.psql')))

$publish = @('-c','SET ROLE sports_share_publisher','-v',"original_receipt_id=$receipt",'-v',"producer_observed_at=$($key.observed_at)",'-f','-','-f',(Join-Path $PSScriptRoot 'ingest.sql'))
$bodyLine = '\set body_b64 ' + [Convert]::ToBase64String($raw)
$first = (Invoke-Sql 'ingest archive observation' $db $publish $bodyLine | Out-String).Trim()
$second = (Invoke-Sql 'repeat the same observation' $db $publish $bodyLine | Out-String).Trim()
if ($first -notmatch '^[1-9][0-9]*$' -or $second -cne $first) {throw 'Batch changed when replayed.'}
$exportArgs = @('-v',"original_receipt_id=$receipt",'-f',(Join-Path $PSScriptRoot 'export.sql'))
$envelope = (Invoke-Sql 'read Alpha view' $db (@('-c','SET ROLE sports_share_alpha_reader')+$exportArgs)) | ConvertFrom-Json
$peer = (Invoke-Sql 'read peer view' $db (@('-c','SET ROLE sports_share_peer_reader')+$exportArgs)) | ConvertFrom-Json
$alphaExport = Read-PilotExport $envelope 'Alpha' $pins['en.1.json'] 116149 $encoding
$peerExport = Read-PilotExport $peer 'Peer' $pins['en.1.json'] 116149 $encoding
Assert-SamePublication $alphaExport $peerExport "openfootball/epl/2022-23/$first" $receipt
$returned = $alphaExport.BodyBytes
$matches = @(($encoding.GetString($returned) | ConvertFrom-Json).matches)
$rounds = @($matches.round | Sort-Object -Unique).Count
$teams = @((@($matches.team1)+@($matches.team2)) | Sort-Object -Unique).Count
if ($matches.Count -ne 380 -or $rounds -ne 38 -or $teams -ne 20) {throw 'Unexpected match, round or team count.'}
$exports = Join-Path $root 'exports'
$null = [IO.Directory]::CreateDirectory($exports)
Assert-PlainDirectory $exports
$folderName = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ')+'-'+[Guid]::NewGuid().ToString('N')
$folder = Join-Path $exports $folderName
$null = New-Item -ItemType Directory -Path $folder -ErrorAction Stop
Write-New (Join-Path $folder 'en.1.json') $returned
Write-New (Join-Path $folder 'manifest.json') $alphaExport.ManifestBytes
$hash = FileDigest (Join-Path $folder 'manifest.json')
$checkedRaw = FileDigest (Join-Path $folder 'en.1.json')
if ($checkedRaw -cne $pins['en.1.json'] -or $hash -cne (BytesDigest $alphaExport.ManifestBytes)) {throw 'Export readback mismatch.'}
$result = [ordered]@{export=$folderName;publication_id=$alphaExport.Manifest.publication_id;manifest_sha256=$hash;
    raw_sha256=$checkedRaw;bytes=$returned.Length;teams=$teams;rounds=$rounds;matches=$matches.Count;
    same_batch_on_repeat=$true;two_reader_roles_verified=$true;exported_utc=[DateTime]::UtcNow.ToString('o')}
Write-New (Join-Path $folder 'complete.json') ($encoding.GetBytes((ConvertTo-Json $result -Compress)))
$result | ConvertTo-Json -Compress
