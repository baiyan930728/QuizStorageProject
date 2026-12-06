(function(root){
  function formatBatchTime(timing){
    if(!timing)return '耗时：暂无记录';
    if(!timing.startedAt)return '耗时：等待开始';
    const value=Number(timing.elapsedSeconds);
    if(!Number.isFinite(value)||value<0)return '耗时：暂无记录';
    const total=Math.floor(value),h=Math.floor(total/3600),m=Math.floor(total%3600/60),s=total%60;
    const duration=h?`${h}小时${m}分${s}秒`:m?`${m}分${s}秒`:`${s}秒`;
    return (timing.finishedAt?'本次耗时：':'已用时间：')+(timing.estimated?'约':'')+duration+(timing.estimated?'（中断估计）':'');
  }
  root.formatBatchTime=formatBatchTime;
  if(typeof module!=='undefined')module.exports=formatBatchTime;
})(typeof window==='undefined'?globalThis:window);
