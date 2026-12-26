import React from 'react';
import {AbsoluteFill, Composition, interpolate, registerRoot, spring, useCurrentFrame, useVideoConfig} from 'remotion';

const palette = {
  title: ['#0c2133','#51dbd0'], text:['#132632','#b8f36d'],
  steps:['#102b35','#57d9e6'], comparison:['#242339','#fbc269'],
  diagram:['#14333a','#77dfbc'], timeline:['#17294b','#9dc7ff'],
  statistic:['#342327','#fbbf80'], checklist:['#172d26','#a5ed80'],
};
const clamp = {extrapolateLeft:'clamp',extrapolateRight:'clamp'};
const defaultProps = {template:'diagram', labels:['Rising tide','Crabs come into the shallows'], frames:90, fps:30, width:1280,height:720, illustrative:false};
function Graphic({template,labels,illustrative}) {
  const frame=useCurrentFrame(); const {fps,width,height,durationInFrames}=useVideoConfig();
  const portrait=height>width, unit=Math.min(width,height), [bg,accent]=palette[template]||palette.text;
  const enter=spring({frame,fps,config:{damping:22,stiffness:100,mass:0.8}});
  const pct=interpolate(frame,[0,Math.max(1,durationInFrames-1)],[0,1],clamp);
  const pad=unit*.08, contentH=height*.68, font=unit*(portrait?.057:.063);
  const card=(label,i)=> {
    const e=spring({frame:Math.max(0,frame-i*5),fps,config:{damping:22,stiffness:115}});
    return <div key={i} style={{display:'flex',alignItems:'center',gap:unit*.025,padding:unit*.03,
      border:'2px solid rgba(255,255,255,.18)',background:'rgba(255,255,255,.065)',borderRadius:unit*.022,
      transform:'translateY('+((1-e)*unit*.045)+'px)',opacity:e,minWidth:0,flex:1}}>
      {['steps','timeline','checklist'].includes(template)&&<div style={{background:accent,color:bg,borderRadius:1000,
        width:unit*.072,height:unit*.072,flexShrink:0,display:'grid',placeItems:'center',fontSize:unit*.035,fontWeight:800}}>{template==='checklist'?'✓':i+1}</div>}
      <div style={{fontSize:font*(labels.length>2?.66:labels.length>1?.78:1),lineHeight:1.18,fontWeight:700,overflowWrap:'anywhere'}}>{label}</div>
    </div>;
  };
  const header = {title:'',text:'',steps:'PROCESS',comparison:'COMPARE',diagram:'ILLUSTRATION',timeline:'SEQUENCE',statistic:'KEY DETAIL',checklist:'CHECKLIST'}[template];
  return <AbsoluteFill style={{background:bg,color:'#f4f9f8',fontFamily:'Arial, sans-serif',overflow:'hidden'}}>
    <AbsoluteFill style={{background:'radial-gradient(ellipse at 12% 5%, '+accent+'28, transparent 60%), linear-gradient(135deg, transparent 45%, #ffffff09 45%, #ffffff09 60%, transparent 60%)'}}/>
    <div style={{position:'absolute',left:pad,right:pad,top:height*.065,display:'flex',alignItems:'center',justifyContent:'space-between',fontSize:unit*.021,fontWeight:800,letterSpacing:unit*.004,color:accent}}>
      <span>{header}</span>{illustrative&&<span style={{fontSize:unit*.018,letterSpacing:0}}>ILLUSTRATION · FOOTAGE UNAVAILABLE</span>}
    </div>
    <div style={{position:'absolute',left:pad,right:pad,top:height*.15,height:contentH,display:'flex',flexDirection:'column',justifyContent:'center',gap:unit*.026,
      transform:'translateY('+((1-enter)*unit*.055)+'px)',opacity:enter}}>
      {['title','text','statistic'].includes(template)&&<><div style={{width:unit*.15,height:unit*.012,background:accent,borderRadius:20,transformOrigin:'left',transform:'scaleX('+enter+')'}}/>
       <div style={{fontSize:Math.min(unit*.092,unit*.092*(65/Math.max(65,labels[0].length))),fontWeight:820,lineHeight:1.1,letterSpacing:-unit*.0014,overflowWrap:'anywhere'}}>{labels[0]}</div>
       {labels.slice(1).map((label,i)=><div key={i} style={{fontSize:unit*.046,lineHeight:1.2,color:accent,fontWeight:650}}>{label}</div>)}</>}
      {template==='diagram'&&<><div style={{display:'flex',alignItems:'center',justifyContent:'center',gap:unit*.016,height:contentH*.26}}>
        <div style={{width:unit*.13,height:unit*.13,borderRadius:'50%',border:'4px solid '+accent,transform:'scale('+(.86+.14*pct)+')',boxShadow:'0 0 '+unit*.034+'px '+accent+'45'}}/>
        <div style={{height:unit*.008,width:unit*.14,background:accent,transformOrigin:'left',transform:'scaleX('+Math.max(.12,pct)+')'}}/>
        <div style={{width:unit*.15,height:unit*.12,borderRadius:unit*.023,border:'4px solid '+accent,transform:'translateX('+((1-pct)*unit*.018)+'px)'}}/>
        </div><div style={{display:'flex',flexDirection:portrait?'column':'row',gap:unit*.023}}>{labels.map(card)}</div></>}
      {['comparison','steps','timeline','checklist'].includes(template)&&<div style={{display:'flex',flexDirection:template==='comparison'&&!portrait?'row':'column',gap:unit*.018,justifyContent:'center',minHeight:0}}>{labels.map(card)}</div>}
    </div>
    <div style={{position:'absolute',left:pad,right:pad,top:height*.84,height:Math.max(3,unit*.007),borderRadius:99,background:'#ffffff20'}}>
      <div style={{height:'100%',width:(pct*100)+'%',background:accent,borderRadius:99}}/>
    </div>
  </AbsoluteFill>;
}
function Root(){return <Composition id="FacelessForgeGraphic" component={Graphic} durationInFrames={90} fps={30} width={1280} height={720}
 defaultProps={defaultProps} calculateMetadata={({props})=>({durationInFrames:props.frames,fps:props.fps,width:props.width,height:props.height})}/>;}
registerRoot(Root);
