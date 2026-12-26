"""Exercise the actual candidate route against disposable, isolated Mongo only."""
import asyncio,os,uuid
from motor.motor_asyncio import AsyncIOMotorClient
from fastapi import HTTPException
from app.routes import api
from app import render
from app.timing import TimingContract
async def main():
    assert os.environ.get('FF_PAID_EGRESS_ARMED')=='0'
    uri=os.environ['FF_MIXED_TEST_MONGO']
    assert uri.startswith('mongodb://ff-mixed-omellk-mongo:27017/')
    client=AsyncIOMotorClient(uri,serverSelectionTimeoutMS=2000)
    for i in range(20):
        try: await client.admin.command('ping'); break
        except Exception: await asyncio.sleep(1)
    else: raise RuntimeError('Isolated Mongo unavailable')
    db=client['ff_mixed_test']
    api.get_db=lambda: db; render.get_db=lambda: db
    pid='fixture-'+uuid.uuid4().hex; owner={'id':'fixture-owner','role':'user'}
    project={'id':pid,'user_id':owner['id'],'owner_id':owner['id'],'topic':'Test harbour','title':'Test harbour','target_duration':20,'content_revision':1,'scene_plan_revision':1,'production_mode':'editorial','aspect_ratio':'16:9','status':'draft'}
    texts=['Check the local rules before you leave. Watch the boats glide along the water.','The waves move across the harbour. Next, measure the shell carefully.']
    scenes=[{'id':f'{pid}-{i}','project_id':pid,'content_revision':1,'scene_number':i+1,'narration_text':s,'duration':30,'start_time':i*30,'end_time':(i+1)*30} for i,s in enumerate(texts)]
    await db.projects.insert_one(project.copy())
    await db.scripts.insert_one({'project_id':pid,'content_revision':1,'full_script':' '.join(texts)})
    await db.scenes.insert_many([x.copy() for x in scenes])
    await db.assets.insert_one({'id':'fixture-keep-'+pid,'project_id':pid,'asset_type':'generated_thumbnail'})
    try:
        await api.repair_scene_timeline(pid,{'id':'other','role':'user'})
        raise AssertionError('Unauthorized repair accepted')
    except HTTPException as e: assert e.status_code==403
    response=await api.repair_scene_timeline(pid,owner)
    actual=await db.scenes.find({'project_id':pid},{'_id':0}).sort('scene_number',1).to_list(10)
    assert [x['id'] for x in actual]==[x['id'] for x in scenes]
    assert [x['narration_text'] for x in actual]==texts
    assert sum(x['duration_frames'] for x in actual)==TimingContract.from_project(project).narration_frames
    assert all(x['visual_plan']['shots'] for x in actual)
    assert await db.scene_timeline_backups.count_documents({'project_id':pid})==1
    assert await db.assets.count_documents({'project_id':pid})==1
    probe=(await db.projects.find_one({'id':pid}))['footage_probe']
    assert probe['mode']=='mixed_media_plan' and probe['planned_remotion']>0 and probe['unfilled_footage_slots']>0
    assert response['project']['id']==pid
    await db.scripts.update_one({'project_id':pid},{'$set':{'full_script':'Changed script'}})
    try:
        await api.repair_scene_timeline(pid,owner)
        raise AssertionError('Script mismatch accepted')
    except HTTPException as e: assert e.status_code==409
    assert await db.scene_timeline_backups.count_documents({'project_id':pid})==1
    print('MIXED_DATABASE_PASS owner protected, stale script rejected, exact timeline, original backup and unchanged asset, truthful probe')
    client.close()
if __name__=='__main__': asyncio.run(main())
