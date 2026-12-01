use crate::{active, native::Target, server::Result, sftp::Sftp, Desktop};
use serde_json::{json,Value};
use std::{fs::{self,File,OpenOptions},io::{Read,Write},path::{Path,PathBuf},sync::atomic::{AtomicU64,Ordering},time::UNIX_EPOCH};

fn err(e:impl std::fmt::Display)->String{e.to_string()}
async fn blocking<T:Send+'static>(f:impl FnOnce()->Result<T>+Send+'static)->Result<T>{tokio::task::spawn_blocking(f).await.map_err(err)?}
fn children(path:&Path)->Result<Value>{
    let mut rows=vec![];
    for entry in fs::read_dir(path).map_err(err)?{
        let entry=entry.map_err(err)?;let Ok(m)=entry.metadata() else{continue};
        rows.push(json!({"name":entry.file_name().to_string_lossy(),"path":entry.path(),"type":if m.is_dir(){"dir"}else{"file"},
            "size":m.len(),"mtime":m.modified().ok().and_then(|v|v.duration_since(UNIX_EPOCH).ok()).map(|d|d.as_secs())}));
    }
    Ok(json!({"path":path,"parent":path.parent(),"entries":rows}))
}
fn child_name(name:&str)->Result<()>{
    if name.trim().is_empty() || [".",".."].contains(&name) || name.contains(['/', '\\']) || name.chars().any(char::is_control){
        return Err("请输入单个有效文件名".into());
    }
    Ok(())
}
fn join(target:&Target,dir:&str,name:&str)->String{
    if target.local(){Path::new(dir).join(name).to_string_lossy().into_owned()}else{format!("{}/{}",dir.trim_end_matches('/'),name)}
}
#[tauri::command]
pub async fn browse(target:Target, path:String, preview:bool)->Result<Value>{
    blocking(move||{
        let path=if target.local()&&path.is_empty(){std::env::var("USERPROFILE").map_err(err)?}else{path};
        if !preview{return if target.local(){children(Path::new(&path))}else{Sftp::new(&target).and_then(|mut s|s.list(&path)).map_err(err)};}
        let limit=256*1024;let mut buf=vec![];
        if target.local(){File::open(&path).map_err(err)?.take(limit as u64+1).read_to_end(&mut buf).map_err(err)?;}
        else{Sftp::new(&target).and_then(|mut s|s.download(&path,&mut buf,Some(limit))).map_err(err)?;}
        let truncated=buf.len()>limit;buf.truncate(limit);
        if buf.contains(&0){return Err("二进制文件，请使用下载。".into());}
        Ok(json!({"text":String::from_utf8_lossy(&buf),"encoding":"UTF-8","truncated":truncated,"size":buf.len()}))
    }).await
}

#[tauri::command]
pub async fn change_file(target:Option<Target>,op:String,path:String,name:String,data:String,etag:String,state:Desktop<'_>)->Result<Value>{
    if op!="save"{child_name(&name)?;}
    let Some(t)=target else{return active(&state)?.modify(&op,&path,&name,&data,&etag).await;};
    blocking(move||{
        let dir=if op=="rename"{
            if t.local(){Path::new(&path).parent().ok_or("没有上级目录")?.to_string_lossy().into_owned()}
            else{path.rsplit_once('/').ok_or("无效路径")?.0.to_owned()}
        }else{path.clone()};
        let dest=join(&t,&dir,&name);
        if t.local(){
            let p=Path::new(&dest);
            match op.as_str(){
                "mkdir"=>fs::create_dir(p).map_err(err)?,
                "touch"=>{File::create_new(p).map_err(err)?;}
                "rename"=>{if p.exists(){return Err("同名文件已存在".into())}fs::rename(path,p).map_err(err)?;}
                _=>return Err("不支持的文件操作".into()),
            }
        }else{let mut s=Sftp::new(&t).map_err(err)?;s.change(&op,if op=="rename"{&path}else{&dest},&dest).map_err(err)?;}
        Ok(json!({"ok":true}))
    }).await
}

struct PendingFile(PathBuf);
impl Drop for PendingFile{fn drop(&mut self){let _=fs::remove_file(&self.0);}}
static SERIAL:AtomicU64=AtomicU64::new(0);
#[tauri::command]
pub async fn transfer(target:Option<Target>,path:String,upload:bool,state:Desktop<'_>)->Result<Value>{
    let server=if target.is_none(){Some(active(&state)?)}else{None};
    let base=path.rsplit(['/', '\\']).next().unwrap_or("download").to_owned();
    let chosen=blocking(move||Ok(if upload{rfd::FileDialog::new().pick_file()}else{rfd::FileDialog::new().set_file_name(&base).save_file()})).await?;
    let Some(chosen)=chosen else{return Ok(json!({"cancelled":true}));};
    let filename=chosen.file_name().ok_or("无效文件名")?.to_string_lossy().into_owned();
    if upload{
        child_name(&filename)?;
        if let Some(s)=server{
            let listing=s.read("files",&path,false).await?;
            if listing["entries"].as_array().is_some_and(|v|v.iter().any(|e|e["name"].as_str()==Some(&filename))){
                return Err("目标已有同名文件，请先重命名。".into());
            }
            s.upload(&path,&chosen).await?;
        }else if let Some(t)=target{
            let dest=join(&t,&path,&filename);
            blocking(move||{let mut input=File::open(chosen).map_err(err)?;
                if t.local(){let mut out=File::create_new(dest).map_err(err)?;std::io::copy(&mut input,&mut out).map_err(err)?;}
                else{Sftp::new(&t).and_then(|mut s|s.upload(&dest,&mut input)).map_err(err)?;}Ok(())}).await?;
        }
    }else{
        let temp=chosen.with_file_name(format!(".easy-vibe-{}-{}.part",std::process::id(),SERIAL.fetch_add(1,Ordering::Relaxed)));
        let mut file=OpenOptions::new().create_new(true).write(true).open(&temp).map_err(err)?;
        let _cleanup=PendingFile(temp.clone());
        if let Some(s)=server{s.download(&path,&mut file).await?;file.flush().map_err(err)?;drop(file);}
        else if let Some(t)=target{blocking(move||{if t.local(){std::io::copy(&mut File::open(path).map_err(err)?,&mut file).map_err(err)?;}
            else{Sftp::new(&t).and_then(|mut s|s.download(&path,&mut file,None)).map_err(err)?;}file.flush().map_err(err)}).await?;}
        fs::rename(temp,chosen).map_err(err)?;
    }
    Ok(json!({"name":filename}))
}
