if(queryTerms().length)render();
else if(initialQuery!==null)syncUrl();
loadCriteria().then(ensureDocuments);
const commitInput=()=>{committedQuery=q.value;syncUrl()};
const handleInput=()=>{commitInput();scheduleRender()};
q.addEventListener('compositionstart',()=>{composing=true;clearTimeout(renderTimer)});
q.addEventListener('compositionend',()=>{composing=false;handleInput()});
q.addEventListener('input',event=>{if(!composing&&!event.isComposing)handleInput()});
q.addEventListener('keydown',event=>{
  if(event.key!=='Enter'||composing||event.isComposing||event.keyCode===229)return;
  clearTimeout(renderTimer);
  if(committedQuery!==q.value)commitInput();
  render();
  if(matchMedia('(pointer:coarse)').matches)q.blur();
});
if(!queryTerms().length&&matchMedia('(pointer:fine)').matches)q.focus();
intro.addEventListener('click',event=>{
  const button=event.target.closest('button[data-q]');if(!button)return;
  q.value=button.dataset.q;commitInput();render();
  if(event.detail===0&&intro.hidden)q.focus();
});
