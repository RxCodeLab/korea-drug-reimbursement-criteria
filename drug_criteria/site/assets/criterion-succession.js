(()=>{
  const note=document.getElementById('criterion-date-status');
  const links=[...document.querySelectorAll('[data-succession]')];
  coverageDate.onChange(value=>{
    if(!/^\d{8}$/.test(value||''))return;
    const states=[...document.querySelectorAll('[data-criterion-edition] [data-coverage-state]')];
    if(states.some(state=>state.dataset.active==='true'))return;
    for(const link of links){
      const {relation,effective,status}=link.dataset;
      if(relation==='successor'?effective<=value:value<effective){
        note.textContent=status;
        note.hidden=false;
      }
    }
  });
})();
