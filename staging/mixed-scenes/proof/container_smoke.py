"""Offline render proof: real Remotion, actual FacelessForge normaliser and caption writer.
Stock and narrated audio are explicitly synthetic test fixtures, not customer output.
Run in the candidate container with --network none, no production mounts or keys.
"""
import asyncio,json,os,subprocess
from pathlib import Path
from unittest.mock import AsyncMock
from app import render
from app.mixed_scene_plan import plan_scene
from app.remotion_graphics import resolve_mixed_visuals
from app.subtitles import write_ass_from_cues
from app.timing import normalize_scene_timeline
P=Path('/proof')
W,H=640,360
TEXTS = [
    'Check your gear first. Watch the boats glide along the water.',
    'The waves move across the harbour. A boat passes the jetty.',
    'Next, measure the shell carefully. Check the local rules before you leave.',
]
def run(*args):
    subprocess.run(list(map(str,args)),check=True,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
def probe(path):
    return json.loads(subprocess.check_output(['ffprobe','-v','error','-count_frames','-show_streams','-show_format','-of','json',str(path)]))
async def main():
    assert os.environ.get('FF_PAID_EGRESS_ARMED')=='0'
    assert os.environ.get('FF_ALLOW_PAID_API_CALLS')=='0'
    assert Path(render.__file__).resolve().is_relative_to('/app/backend/app')
    scenes=normalize_scene_timeline([{'id':f's{i}','scene_number':i+1,'narration_text':x} for i,x in enumerate(TEXTS)], narration_frames=540)
    assert sum(s['duration_frames'] for s in scenes)==540
    assert len([s for s in scenes if plan_scene(s)])==3
    # A generated test pattern stands in for the already approved real-world stock asset.
    fixture=P/'fixture-stock.mp4'
    run('ffmpeg','-y','-f','lavfi','-i','testsrc2=size=640x360:rate=30','-t','4','-c:v','libx264','-pix_fmt','yuv420p',fixture)
    async def fixture_resolve(scene,*args,**kwargs):
        assert kwargs['allow_fallback'] is False and kwargs['topup'] is False
        return [(fixture,'video')] if scene['scene_number']==2 else []
    resolver=AsyncMock(side_effect=fixture_resolve)
    visuals,rows,receipts,summary=await resolve_mixed_visuals(scenes,{},[],P,W,H,resolver)
    assert any(x['source']=='footage' for x in summary),summary
    assert any(x['planned']=='remotion' and x['source']=='remotion' and not x['illustrative'] for x in summary),summary
    assert any(x['illustrative'] for x in summary),summary
    assert sum(x['frames'] for x in summary)==540
    assert max(x['frames'] for x in summary)<=120
    clips=[]; captions=[]; frame=0
    for (visuals_for_scene,scene),shots in zip(visuals,rows):
        for (path,kind),shot in zip(visuals_for_scene,shots):
            out=P/f'cut{len(clips):02d}.mp4'
            command=render._ffmpeg_normalise_video(path,shot['frames']/30,out,w=W,h=H,grade=None,punch_in=False)
            run(*command)
            actual=int(probe(out)['streams'][0]['nb_read_frames'])
            assert actual==shot['frames'],(out.name,actual,shot['frames'])
            clips.append(out); captions.append({'start':frame/30,'end':(frame+shot['frames'])/30,'text':shot['narration']}); frame+=shot['frames']
    concat=P/'concat.txt'
    concat.write_text(''.join(f"file '{p}'\n" for p in clips))
    silent=P/'mixed-silent.mp4'
    run('ffmpeg','-y','-f','concat','-safe','0','-i',concat,'-c','copy',silent)
    ass=P/'proof.ass'
    write_ass_from_cues(captions,ass,play_res_x=W,play_res_y=H)
    final=P/'mixed-captioned.mp4'
    run('ffmpeg','-y','-i',silent,'-i',P/'fixture-voice.wav','-vf',f'ass={ass}','-af','apad','-t','18','-c:v','libx264','-pix_fmt','yuv420p','-c:a','aac',final)
    info=probe(final); v=next(x for x in info['streams'] if x['codec_type']=='video')
    assert int(v['nb_read_frames'])==540 and int(v['width'])==W and int(v['height'])==H
    assert any(x['codec_type']=='audio' for x in info['streams'])
    assert abs(float(info['format']['duration'])-18)<0.05
    receipt={'seconds':18,'frames':540,'shots':summary,'graphics':list(receipts.values()),'voice':'offline synthetic fixture','captions':'burned fixture cue timing; not STT verification','asset':'original synthetic test pattern','provider_egress':'container network none'}
    (P/'mixed-receipt.json').write_text(json.dumps(receipt,indent=2))
    print('MIXED_CONTAINER_PASS',json.dumps({'frames':540,'shots':len(summary),'planned_graphics':sum(x['planned']=='remotion' for x in summary),'footage':sum(x['source']=='footage' for x in summary),'disclosed_missing':sum(x['illustrative'] for x in summary),'audio':True,'captions':True}))
if __name__=='__main__': asyncio.run(main())
