// Run the official local client once over an existing authenticated SSH session.
// The archive job supplies its own database login through the encrypted input stream.
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const child = require('node:child_process');
const z = require('node:zlib');

function locate() {
  const ps = [
    "$ErrorActionPreference='Stop'",
    "$s=@(Get-CimInstance Win32_Service|Where-Object {$_.Name -match 'postgres' -and $_.State -eq 'Running'})",
    "if($s.Count -ne 1){throw 'service count'}",
    "$line=$s[0].PathName",
    "$b=[regex]::Match($line,'(?i)^\\s*\"?(.+?\\.exe)\"?(?:\\s|$)').Groups[1].Value",
    "$m=[regex]::Match($line,'(?i)(?:^|\\s)-D\\s+(?:\"([^\"]+)\"|(\\S+))')",
    "$d=$m.Groups[1].Value+$m.Groups[2].Value",
    "$pidfile=[IO.File]::ReadAllLines((Join-Path $d 'postmaster.pid'))",
    "$p=Get-Process -Id ([int]$pidfile[0])",
    "if($p.ProcessName -ne 'postgres' -or $p.Path -ine (Join-Path (Split-Path $b) 'postgres.exe')){throw 'instance'}",
    "[pscustomobject]@{exe=(Join-Path (Split-Path $b) 'psql.exe');port=[int]$pidfile[3]}|ConvertTo-Json -Compress"
  ].join(';');
  return JSON.parse(child.execFileSync('powershell.exe', ['-NoProfile','-NonInteractive','-EncodedCommand',Buffer.from(ps,'utf16le').toString('base64')], {stdio:['ignore','pipe','pipe'],encoding:'utf8'}).trim());
}
function run() {
  const input = JSON.parse(z.gunzipSync(fs.readFileSync(0)).toString('utf8'));
  const roles = new Set(['postgres','pm_history_center_writer','pm_history_alpha_read','pm_history_peer_read','pm_history_public_read']);
  if (!roles.has(input.login)) throw Error('unknown archive role');
  const db = locate();
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.toUpperCase().startsWith('PG')));
  Object.assign(env, {PGPASSWORD:input.binding, PGCLIENTENCODING:'UTF8', PGCONNECT_TIMEOUT:'10', PGPASSFILE:'NUL'});
  const result = child.spawnSync(db.exe, ['-X','-qAt','-w','-h','localhost','-p',String(db.port),'-U',input.login,'-d','pm_shared_sports_pilot','-v','ON_ERROR_STOP=1','-v','VERBOSITY=verbose','-f','-'],
    {env, input:Buffer.from(input.sql,'base64'), windowsHide:true, maxBuffer:256*1024*1024});
  delete env.PGPASSWORD;
  if (result.status !== 0) {
    const err=String(result.stderr || '');
    const state=err.match(/(?:ERROR|FATAL):\s+([A-Z0-9]{5}):/);
    const line=err.match(/psql:<stdin>:(\d+):/);
    const causes=['Full file required','Receipt contradicts','Original publisher receipt conflicts','Version already has','File SHA-256','Dataset registration conflicts','permission denied','password authentication failed','role ','database system is','Batch still has missing','invalid byte sequence','value too long','duplicate key','syntax error','already exists','function ','column ','could not','no pg_hba','violates check constraint','relation ','does not exist','Expected the marked','Unexpected existing','Dataset unavailable'];
    process.stderr.write(JSON.stringify({stage:'sql',state:state?.[1]||null,line:line?.[1]||null,labels:causes.filter(k=>err.includes(k))}));
    process.exit(1);
  }
  process.stdout.write(z.gzipSync(result.stdout,{level:2}));
}
try {run();} catch(e) {process.stderr.write(JSON.stringify({stage:'client',kind:e.name}));process.exit(2);}
