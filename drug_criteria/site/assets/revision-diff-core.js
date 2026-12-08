const RevisionDiff=(()=>{
  const normalize=value=>value.normalize('NFC').replace(/[ \t\u00a0]+/g,' ').trim();
  function changed(before,after){
    const n=before.length,m=after.length;
    if(n*m>2500000){
      const remaining=new Map();
      for(const row of after)remaining.set(row,(remaining.get(row)||0)+1);
      const remove=before.flatMap((row,index)=>{
        const count=remaining.get(row)||0;
        if(!count)return [{kind:'del',index}];
        remaining.set(row,count-1);
        return [];
      });
      return [...remove,...after.flatMap((row,index)=>{
        const count=remaining.get(row);
        if(!count)return [];
        remaining.set(row,count-1);
        return [{kind:'ins',index}];
      })];
    }
    const width=m+1,lengths=new Uint32Array((n+1)*width);
    for(let i=n-1;i>=0;i--)for(let j=m-1;j>=0;j--){
      const at=i*width+j;
      lengths[at]=before[i]===after[j]?1+lengths[at+width+1]:Math.max(lengths[at+width],lengths[at+1]);
    }
    const edits=[];
    let i=0,j=0;
    while(i<n||j<m){
      if(i<n&&j<m&&before[i]===after[j]){i++;j++;continue}
      if(i<n&&(j===m||lengths[(i+1)*width+j]>=lengths[i*width+j+1]))edits.push({kind:'del',index:i++});
      else edits.push({kind:'ins',index:j++});
    }
    return edits;
  }
  function splitText(blocks){
    const lines=[],rows=[];
    for(const line of blocks.join('\n').split(/\r\n?|\n/)){
      if(/\s\|\s/.test(line))rows.push({caption:'원문 표',cells:line.split(/\s+\|\s+/).map(normalize)});
      else if(normalize(line))lines.push(normalize(line));
    }
    return {lines,rows};
  }
  function compare(before,after){
    const old=splitText(before.prose),next=splitText(after.prose);
    const oldRows=[...old.rows,...before.rows],newRows=[...next.rows,...after.rows];
    const rowKey=row=>JSON.stringify([normalize(row.caption),row.cells.map(normalize),row.spans||[]]);
    return {
      prose:changed(old.lines,next.lines).map(({kind,index})=>({kind,text:(kind==='ins'?next.lines:old.lines)[index]})),
      rows:changed(oldRows.map(rowKey),newRows.map(rowKey)).map(({kind,index})=>
        ({kind,...(kind==='ins'?newRows:oldRows)[index]})),
    };
  }
  return {compare};
})();
if(typeof module!=='undefined'&&module.exports)module.exports=RevisionDiff;
