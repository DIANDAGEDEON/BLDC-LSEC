"""Check a BLDC-LSEC release or recreate its measurement tree from raw captures."""
import argparse
import csv
import gzip
import hashlib
import shutil
from pathlib import Path
from tempfile import NamedTemporaryFile

def table(path):
    with path.open(encoding='utf-8-sig',newline='') as f:
        return list(csv.DictReader(f,strict=True))

def inside(root, relative):
    path=(root/relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f'Path outside dataset: {relative}')
    return path

def digest(stream):
    return hashlib.file_digest(stream,'sha256').hexdigest()

def digest_and_size(stream):
    value=hashlib.sha256(); size=0
    while chunk:=stream.read(2**20):
        value.update(chunk); size+=len(chunk)
    return value.hexdigest(),size

def integer(record,field,context):
    try:value=int(record[field])
    except (KeyError,ValueError) as exc:raise ValueError(f'Invalid {field} in {context}') from exc
    if value<0:raise ValueError(f'Negative {field} in {context}')
    return value

def catalog(dataset):
    path=dataset/'catalog_sha256.txt'
    entries={}
    for number,line in enumerate(path.read_text(encoding='ascii').splitlines(),1):
        if len(line)<67 or line[64:66]!='  ':raise ValueError(f'Malformed catalog line {number}')
        want=try_hash_value(line[:64])
        name=line[66:]
        if not name or Path(name).name!=name:raise ValueError(f'Catalog entry is not a root filename: {name!r}')
        if name in entries:raise ValueError(f'Duplicate catalog entry: {name}')
        entries[name]=want
    actual={p.name for p in dataset.iterdir() if p.is_file() and p.name!='catalog_sha256.txt'}
    if set(entries)!=actual:
        raise ValueError(f'Catalog coverage differs from root files: missing={sorted(actual-set(entries))}, extra={sorted(set(entries)-actual)}')
    for name,want in entries.items():
        with (dataset/name).open('rb') as stream:got=digest(stream)
        if got!=want:raise ValueError(f'Catalog SHA-256 mismatch: {name}')
    return len(entries)

def try_hash_value(value):
    if len(value)!=64 or any(c not in '0123456789abcdef' for c in value):
        raise ValueError(f'Invalid catalog SHA-256: {value!r}')
    return value

def restore(target, record, original):
    # Write a new archive, then verify. A previously distributed gzip may use a different zlib version.
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent,delete=False) as tmp:
        temporary=Path(tmp.name)
    try:
        with original.open('rb') as source, temporary.open('wb') as output:
            if target.suffix=='.gz':
                with gzip.GzipFile(filename='',mode='wb',fileobj=output,compresslevel=1,mtime=0) as zipped:
                    shutil.copyfileobj(source,zipped,2**20)
            else:
                shutil.copyfileobj(source,output,2**20)
        opener=gzip.open if target.suffix=='.gz' else open
        with opener(temporary,'rb') as data:
            source_hash,source_size=digest_and_size(data)
            if source_hash!=record['source_sha256'] or source_size!=integer(record,'source_bytes',record['path']):
                raise ValueError(f'Changed input: {original}')
        if target.exists(): raise FileExistsError(target)
        temporary.rename(target)
    finally:
        temporary.unlink(missing_ok=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('dataset',type=Path,help='Release folder containing catalog_sha256.txt and file_manifest.csv')
    p.add_argument('--decoded',action='store_true',help='Also verify the original digital CSV bytes')
    p.add_argument('--run-id',help='Only the named run')
    p.add_argument('--recreate',type=Path,metavar='CAPTURE_ROOT',help='Recreate selected measurement files from the original local captures')
    p.add_argument('--output',type=Path,help='New directory required with --recreate')
    a=p.parse_args()
    if bool(a.recreate)!=bool(a.output):p.error('Use --recreate and --output together.')
    if a.output and a.output.exists():p.error('A new output directory is required.')
    dataset=a.dataset.resolve()
    catalog_count=catalog(dataset)
    ledger=table(dataset/'selection.csv')
    records=table(dataset/'run_index.csv')
    manifest=table(dataset/'file_manifest.csv')
    selected={}
    for row in ledger:
        if row['included']!='1':continue
        key=(row['campaign'],row['condition'],row['repeat'])
        if key in selected:raise ValueError(f'Duplicate included selection identity: {key}')
        selected[key]=row
    if len(records)!=len(selected) or len({r['run_id'] for r in records})!=len(records):
        raise ValueError('Index identities or selection counts disagree.')
    paths={};directories=set()
    for r in records:
        key=(r['campaign'],r['condition'],r['repeat'])
        if key not in selected:raise ValueError(f'Index row has no included selection: {key}')
        if r['relative_directory'] in directories:raise ValueError(f'Duplicate relative directory: {r["relative_directory"]}')
        directories.add(r['relative_directory'])
        source=selected[key]['source_directory']
        for name in ['run.json','msp.csv','f280.csv','digital.csv.gz']+(['pi.csv'] if r['campaign']=='PI_Controller' else []):
            relative=r['relative_directory']+'/'+name
            if relative in paths:raise ValueError(f'Duplicate indexed measurement path: {relative}')
            paths[relative]=(r['run_id'],r['source_digital_sha256'],source+'/'+name.removesuffix('.gz'))
    manifest_by_path={}
    for item in manifest:
        rel=item['path']
        if rel in manifest_by_path:raise ValueError(f'Duplicate manifest path: {rel}')
        inside(dataset,rel)
        integer(item,'bytes',rel);integer(item,'source_bytes',rel)
        manifest_by_path[rel]=item
    if set(paths)!=set(manifest_by_path):
        raise ValueError('Manifest and run index disagree.')
    runs=dataset/'runs'
    physical={p.relative_to(dataset).as_posix() for p in runs.rglob('*') if p.is_file()}
    if physical!=set(manifest_by_path):
        raise ValueError(f'Manifest coverage differs from measurement tree: missing={len(physical-set(manifest_by_path))}, extra={len(set(manifest_by_path)-physical)}')
    if a.run_id and a.run_id not in {r['run_id'] for r in records}:p.error('Unknown run ID')
    n=0
    for item in manifest:
        rel=item['path']; run_id, digital_sha, local=paths[rel]
        if a.run_id and run_id!=a.run_id:continue
        if rel.endswith('.gz') and item['source_sha256']!=digital_sha:raise ValueError(f'Index digest mismatch: {rel}')
        if a.recreate:
            restore(inside(a.output,rel),item,inside(a.recreate,local))
        else:
            f=inside(dataset,rel)
            if f.stat().st_size!=integer(item,'bytes',rel):raise ValueError(f'Length mismatch: {rel}')
            with f.open('rb') as stream:
                archive_hash,archive_size=digest_and_size(stream)
            if archive_hash!=item['sha256'] or archive_size!=integer(item,'bytes',rel):raise ValueError(f'Archive mismatch: {rel}')
            if a.decoded and f.suffix=='.gz':
                with gzip.open(f,'rb') as stream:
                    source_hash,source_size=digest_and_size(stream)
                if source_hash!=item['source_sha256'] or source_size!=integer(item,'source_bytes',rel):raise ValueError(f'Decoded source mismatch: {rel}')
            elif f.suffix!='.gz':
                if archive_hash!=item['source_sha256'] or archive_size!=integer(item,'source_bytes',rel):raise ValueError(f'Source identity mismatch: {rel}')
        n+=1
    print(f'{catalog_count} root catalog files and {n} measurement files verified.')
if __name__=='__main__':
    main()
