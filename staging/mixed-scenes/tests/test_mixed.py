import unittest, sys, json, tempfile, asyncio
from pathlib import Path
from unittest.mock import patch, AsyncMock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
from app.mixed_scene_plan import plan_scene, choose_sources, footage_slots, with_mixed_plans, graphic_job
from app.remotion_graphics import resolve_mixed_visuals
def scene(text='First, check the rules. Then use your net.', frames=180, n=2):
    return {'id':str(n),'scene_number':n,'narration_text':text,'duration_frames':frames,'duration':frames/30}
class MixedTests(unittest.TestCase):
    def test_graphics_are_planned_even_with_stock(self):
        p=plan_scene(scene())
        r=choose_sources(p,[(Path('clip.mp4'),'video')],scene_number=2)
        self.assertTrue(all(x['source']=='remotion' and not x['illustrative'] for x in r))
    def test_stock_and_graphics_coexist(self):
        p=plan_scene(scene('Watch the boats glide along the water. Next check the rules.'))
        self.assertEqual([x['kind'] for x in p['shots']],['footage','remotion'])
        r=choose_sources(p,[(Path('clip.mp4'),'video')],scene_number=2)
        self.assertEqual([x['source'] for x in r],['footage','remotion'])
    def test_missing_stock_is_labelled(self):
        p=plan_scene(scene('Watch the boats glide along the water. Next check the rules.'))
        r=choose_sources(p,[],scene_number=2)
        self.assertTrue(r[0]['illustrative']); self.assertFalse(r[1]['illustrative'])
    def test_actual_required_fails_closed_even_with_generic_stock(self):
        p=plan_scene(scene('This actual footage shows the original event.',90))
        with self.assertRaisesRegex(ValueError,'verified shot-level'):
            choose_sources(p,[(Path('generic.mp4'),'video')],scene_number=2)
    def test_equal_clock_and_words(self):
        text=' '.join(['Look at the ocean water and the waves.']*12)
        p=plan_scene(scene(text,719))
        self.assertEqual(sum(x['frames'] for x in p['shots']),719)
        self.assertLessEqual(max(x['frames'] for x in p['shots']),120)
        self.assertEqual(' '.join(x['narration'] for x in p['shots']),text)
        self.assertEqual([x['start_frame'] for x in p['shots']],[sum(y['frames'] for y in p['shots'][:i]) for i in range(len(p['shots']))])
    def test_commercial_unchanged(self):
        s=[scene()]; self.assertEqual(with_mixed_plans({'production_mode':'commercial_ad'},s),s)
    def test_graphic_job_portrait_and_landscape(self):
        sh=plan_scene(scene())['shots'][0]
        for w,h in [(1080,1920),(1920,1080)]:
            j=graphic_job(sh,id='s001',width=w,height=h)
            self.assertEqual((j['width'],j['height']),(w,h))
    def test_sparse_fails(self):
        with self.assertRaises(ValueError): plan_scene(scene('Wait.',300))
    def test_local_graphics_skip_stock_fetch(self):
        resolver=AsyncMock()
        with tempfile.TemporaryDirectory() as tmp:
            def render(jobs,work): return {j['id']:(Path(tmp)/f"{j['id']}.mp4",{'engine':'remotion'}) for j in jobs}
            with patch('app.remotion_graphics.render_batch',side_effect=render):
                visuals, rows, receipts, summary=asyncio.run(resolve_mixed_visuals([scene()],{},[],Path(tmp),1280,720,resolver))
        resolver.assert_not_awaited()
        self.assertTrue(all(x['source']=='remotion' for x in summary))
        self.assertEqual(len(receipts),len(rows[0]))
if __name__=='__main__':unittest.main()
