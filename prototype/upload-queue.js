// Each file is an independent upload. Retrying failures never resends successes.
(function(root){
  class UploadQueue {
    constructor(){this.items=[];this.running=false}
    setFiles(files){
      if(this.running)throw Error('正在上传，请等待本轮结束');
      this.items=Array.from(files).map((file,index)=>({key:String(index),file,answer:null,
        name:file.name.replace(/\.[^.]+$/,''),state:'ready',error:'',result:null,
        requestId:typeof crypto.randomUUID==='function'?crypto.randomUUID():Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,'0')).join(''),settings:null}));
    }
    async run(send,changed=()=>{},onlyKey=null){
      if(this.running)return;
      this.running=true;
      try{
        for(const item of this.items){
          if(onlyKey!==null&&item.key!==onlyKey||!['ready','failed'].includes(item.state))continue;
          item.state='uploading';item.error='';changed(item);
          try{item.result=await send(item);item.state='saved'}
          catch(error){item.error=error.message||String(error);item.state='failed'}
          changed(item);
        }
      }finally{this.running=false;changed()}
    }
  }
  root.UploadQueue=UploadQueue;
  if(typeof module!=='undefined')module.exports=UploadQueue;
})(typeof window==='undefined'?globalThis:window);
