"""Read-only analysis of actual existing MP4 files, no paid models or network.
Output is a technical receipt, not visual relevance or publish approval.
Input: private repair_audit.py JSON output, path to local files inside container.
"""
from __future__ import annotations
import argparse, collections, hashlib, json, os, pathlib, re, subprocess, sys
from datetime import datetime, timezone
def run(args, timeout):
    return subprocess.run(["nice","-n","15",*args],capture_output=True,text=True,timeout=timeout)
def sha(path):
    h=hashlib.sha256()
    with open(path,"rb") as f:
        for block in iter(lambda:f.read(1024*1024),b""): h.update(block)
    return h.hexdigest()
def spans(log, label, duration):
    # blackdetect/freezedetect/silencedetect emit start/end pairs.
    pat=rf"{label}_(start|end)\s*[:=]\s*(-?[0-9]+(?:\.[0-9]+)?)"
    result=[]; start=None
    for kind,value in re.findall(pat,log):
        if kind=="start": start=float(value)
        elif start is not None:
            end=float(value); result.append([round(start,3),round(end,3)]); start=None
    if start is not None: result.append([round(start,3),round(duration,3)])
    return [s for s in result if s[1]>s[0]]
def inspect(path,target=None):
    row={"file_sha256":sha(path),"bytes":pathlib.Path(path).stat().st_size}
    p=run(["ffprobe","-v","error","-show_streams","-show_format","-of","json",path],60)
    if p.returncode: return row|{"state":"probe_failed"}
    data=json.loads(p.stdout); streams=data["streams"]
    v=next((s for s in streams if s["codec_type"]=="video"),None)
    a=next((s for s in streams if s["codec_type"]=="audio"),None)
    d=float(data["format"]["duration"]); row.update({"duration":d,"video_codec":v.get("codec_name") if v else None,"audio_codec":a.get("codec_name") if a else None,"width":v.get("width") if v else None,"height":v.get("height") if v else None,"fps":v.get("avg_frame_rate") if v else None,"target":target})
    if not v: return row|{"state":"no_video"}
    cmd=["ffmpeg","-hide_banner","-nostdin","-threads","2","-filter_threads","1","-i",path,"-map","0:v:0","-vf","scale=320:-2,blackdetect=d=0.5:pix_th=0.10,freezedetect=n=-60dB:d=4"]
    if a: cmd+=["-map","0:a:0","-af","silencedetect=n=-45dB:d=2,volumedetect"]
    cmd+=["-f","null","-"]
    try: f=run(cmd,max(180,min(1200,int(d*2+60))))
    except subprocess.TimeoutExpired: return row|{"state":"decode_timeout"}
    log=f.stderr
    black=spans(log,"black",d); freeze=spans(log,"freeze",d); silence=spans(log,"silence",d)
    row.update({"decode_exit":f.returncode,"black_spans":black,"freeze_spans":freeze,"silence_spans":silence})
    mean=re.search(r"mean_volume:\s*(-?[\d.]+) dB",log)
    peak=re.search(r"max_volume:\s*(-?[\d.]+) dB",log)
    row.update({"mean_dbfs":float(mean.group(1)) if mean else None,"peak_dbfs":float(peak.group(1)) if peak else None})
    fails=[]
    if f.returncode or re.search(r"(?:error while decoding|invalid data found|corrupt decoded frame|decode_slice_header error)",log,re.I): fails.append("decode")
    if not a: fails.append("missing_audio")
    if black: fails.append("black_frames")
    if freeze: fails.append("holds_4s_or_more")
    # Only flag silence after opening bumper, not intentional quiet at the beginning.
    if any(b-max(2.5,s)>=2 for s,b in silence): fails.append("silent_gaps_2s_after_intro")
    if target:
        try:
            if abs(d-float(target))>0.15: fails.append("render_target_mismatch")
        except (TypeError,ValueError): pass
    row["technical_flags"]=fails
    row["state"]="technical_flags" if fails else "technical_checks_passed"
    row["creative_review"]="not_assessed";row["release_eligible"]=False
    return row
def main():
    p=argparse.ArgumentParser();p.add_argument("manifest");p.add_argument("--output",required=True);p.add_argument("--one",help="local file instead of JSON manifest",action="store_true");args=p.parse_args()
    jobs=[{"path":args.manifest,"job_id":"provided_sample"}] if args.one else json.load(open(args.manifest))["jobs"]
    results=[]; cache={}
    for j in jobs:
        path=j.get("path")
        if not path: result={"state":"missing_local_file"}
        elif path in cache: result=cache[path]
        else:
            try: result=inspect(path,j.get("target"))
            except Exception as e: result={"state":"inspection_error","error":type(e).__name__}
            cache[path]=result
        results.append({**j,**result})
        # Persist after each job; never imply an incomplete scan is complete.
        data={"scanned":len(results),"total":len(jobs),"done":len(results)==len(jobs),"at":datetime.now(timezone.utc).isoformat(),"summary":dict(collections.Counter(r["state"] for r in results)),"jobs":results}
        out=pathlib.Path(args.output); tmp=out.with_suffix(".tmp");tmp.write_text(json.dumps(data,indent=2));tmp.replace(out)
        print(j.get("job_id"),result["state"],result.get("technical_flags"),flush=True)
if __name__=="__main__": main()
