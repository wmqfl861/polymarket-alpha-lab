// Finite SSH-invoked receiver for content-addressed Zstandard chunks. It holds no database bindings.
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const zlib = require('node:zlib');

const hex = /^[a-f0-9]{64}$/;
const maxChunk = 8 * 1024 * 1024;
const maxBundle = 512 * 1024 * 1024;
const digest = bytes => crypto.createHash('sha256').update(bytes).digest('hex');

function plainDirectory(dir) {
    fs.mkdirSync(dir, {recursive: true, mode: 0o700});
    const st = fs.lstatSync(dir);
    if (!st.isDirectory() || st.isSymbolicLink()) throw Error('directory');
}
function plainFile(name) {
    if (!fs.existsSync(name)) return false;
    const st = fs.lstatSync(name);
    if (!st.isFile() || st.isSymbolicLink()) throw Error('file');
    return true;
}
async function hashFile(name) {
    const h = crypto.createHash('sha256');
    for await (const block of fs.createReadStream(name)) h.update(block);
    return h.digest('hex');
}
function frameReader(source) {
    const it = source[Symbol.asyncIterator]();
    let tail = Buffer.alloc(0);
    return async function read(n, optional = false) {
        const output = Buffer.alloc(n);
        let filled = 0;
        while (filled < n) {
            if (!tail.length) {
                const next = await it.next();
                if (next.done) {
                    if (optional && !filled) return null;
                    throw Error('truncated');
                }
                tail = next.value;
            }
            const k = Math.min(tail.length, n - filled);
            tail.copy(output, filled, 0, k);
            filled += k;
            tail = tail.subarray(k);
        }
        return output;
    };
}
async function main() {
    const [action, group] = process.argv.slice(2);
    if (!hex.test(group) || !['status','put','push','clean'].includes(action)) throw Error('request');
    const local = process.env.LOCALAPPDATA;
    if (!local || !path.isAbsolute(local)) throw Error('local');
    const root = path.join(local,'pm-shared-history-bulk-v1');
    const dir = path.join(root, group);
    plainDirectory(root);
    plainDirectory(dir);
    if (action === 'clean') {
        // This directory is dedicated to the exact validated bundle. It contains only our own filenames.
        for (const f of fs.readdirSync(dir)) {
            if (!/^(?:body\.bin|part-\d{1,3}|\.tmp-[0-9a-f-]+)$/.test(f)) throw Error('unexpected');
            const target = path.join(dir,f);
            plainFile(target);
            fs.unlinkSync(target);
        }
        fs.rmdirSync(dir);
        process.stdout.write('{"clean":true}');
        return;
    }
    const read = frameReader(process.stdin);
    const headerSize = (await read(4)).readUInt32BE(0);
    if (headerSize > 96*1024) throw Error('header');
    const header = JSON.parse((await read(headerSize)).toString('utf8'));
    if (header.group !== group || !Array.isArray(header.parts) || header.parts.length < 1 ||
        header.parts.length > Math.ceil(maxBundle/maxChunk)) throw Error('metadata');
    for (const p of header.parts) if (!hex.test(p.sha256) || !Number.isSafeInteger(p.bytes) ||
        p.bytes < 0 || p.bytes > maxChunk) throw Error('chunk');
    const file = path.join(dir,'body.bin');
    const length = header.parts.reduce((n,p) => n+p.bytes,0);
    if (length > maxBundle) throw Error('length');
    if (action === 'status') {
        if (plainFile(file) && fs.statSync(file).size===length && await hashFile(file)===group) {
            process.stdout.write(JSON.stringify({ready:true,missing:[]}));
            return;
        }
        const missing=[];
        for (let i=0;i<header.parts.length;i++) {
            const part=path.join(dir,'part-'+i);
            const expected=header.parts[i];
            if (!plainFile(part) || fs.statSync(part).size!==expected.bytes || await hashFile(part)!==expected.sha256) missing.push(i);
        }
        process.stdout.write(JSON.stringify({ready:false,missing}));
        return;
    }
    const received = new Set();
    while (true) {
        const frame = await read(8,true);
        if (!frame) break;
        const i = frame.readUInt32BE(0), size=frame.readUInt32BE(4);
        if (i>=header.parts.length || size>maxChunk+65536 || received.has(i)) throw Error('frame');
        const expected=header.parts[i];
        const raw = zlib.zstdDecompressSync(await read(size),{maxOutputLength:Math.max(1,expected.bytes)});
        if (raw.length!==expected.bytes || digest(raw)!==expected.sha256) throw Error('chunk-digest');
        const temp=path.join(dir,'.tmp-'+crypto.randomUUID());
        fs.writeFileSync(temp,raw,{flag:'wx',mode:0o600,flush:true});
        fs.renameSync(temp,path.join(dir,'part-'+i));
        received.add(i);
    }
    if (action === 'put') {
        process.stdout.write(JSON.stringify({received:[...received]}));
        return;
    }
    const temp=path.join(dir,'.tmp-'+crypto.randomUUID());
    const hash=crypto.createHash('sha256');
    const output=await fs.promises.open(temp,'wx',0o600);
    try {
        for (let i=0;i<header.parts.length;i++) {
            const part=path.join(dir,'part-'+i);
            if (!plainFile(part)) throw Error('missing-part');
            for await (const block of fs.createReadStream(part)) {
                hash.update(block);
                await output.writeFile(block);
            }
        }
        if (hash.digest('hex')!==group || (await output.stat()).size!==length) throw Error('bundle-digest');
    } catch (e) {
        await output.close();
        fs.unlinkSync(temp);
        throw e;
    }
    await output.close();
    fs.renameSync(temp,file);
    process.stdout.write(JSON.stringify({ready:true,bytes:length,sha256:group}));
}
main().catch(() => {process.stderr.write('{"stage":"bulk_staging","kind":"invalid_or_interrupted"}');process.exitCode=1;});
