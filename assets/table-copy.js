if(navigator.clipboard?.writeText){
  for(const button of document.querySelectorAll('.table-copy')){
    const list=button.closest('.table-toggle');
    const status=button.nextElementSibling;
    button.hidden=false;
    button.addEventListener('click',async()=>{
      status.textContent='';
      try{
        await navigator.clipboard.writeText(list.querySelector('.table-facts').textContent);
        status.textContent='텍스트를 복사했습니다.';
      }catch{
        status.textContent='텍스트를 선택해 복사해 주세요.';
      }
    });
  }
}
