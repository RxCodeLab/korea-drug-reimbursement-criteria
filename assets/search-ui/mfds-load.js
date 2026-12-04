const mfdsBuild=__MFDS_BUILD__;
class StaleBuild extends Error{}
const checkBuild=file=>{if(file.build!==mfdsBuild)throw new StaleBuild(`product data build ${file.build}`);return file};
const MFDS_FILE_CACHE=200,PRODUCT_QUERY_CACHE=8;
const remember=(cache,key,value,limit)=>{cache.set(key,value);if(cache.size>limit)cache.delete(cache.keys().next().value);value.catch(()=>{if(cache.get(key)===value)cache.delete(key)})};
const mfdsFiles=new Map();
function loadMfds(path){
  if(!mfdsFiles.has(path))remember(mfdsFiles,path,getJson(`mfds/${path}?v=${mfdsBuild}`).then(checkBuild),MFDS_FILE_CACHE);
  return mfdsFiles.get(path);
}
function fullIndex(){
  if(!data.mfds.promise){
    data.mfds.state='loading';
    data.mfds.promise=getJson(`mfds/search-index.json?v=${mfdsBuild}`).then(checkBuild).then(raw=>{
      data.mfds={full:buildMfdsIndex(raw),promise:data.mfds.promise,state:'ready'};ensureDocuments();return data.mfds.full;
    }).catch(error=>{data.mfds={full:null,promise:null,state:'failed'};ensureDocuments();throw error});
  }
  return data.mfds.promise;
}
const productQueries=new Map();
function productsFor(terms){
  if(data.mfds.full)return Promise.resolve({index:data.mfds.full,matches:matchMfds(data.mfds.full,terms)});
  const key=terms.join(' ');
  if(!productQueries.has(key))remember(productQueries,key,productResults(terms,loadMfds,fullIndex),PRODUCT_QUERY_CACHE);
  return productQueries.get(key);
}
