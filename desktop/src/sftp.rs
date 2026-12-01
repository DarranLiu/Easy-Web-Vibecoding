use crate::native::Target;
use std::{io::{self, Read, Write}, process::{Child, ChildStdin, ChildStdout}};
use serde_json::{json, Value};

type R<T> = io::Result<T>;
fn invalid(msg: &str) -> io::Error { io::Error::new(io::ErrorKind::InvalidData, msg) }
fn num(n:u32) -> Vec<u8> { n.to_be_bytes().to_vec() }
fn field(b:&[u8]) -> Vec<u8> { [num(b.len() as u32), b.to_vec()].concat() }
fn take<'a>(wire:&mut &'a [u8], n:usize) -> R<&'a [u8]> {
    if wire.len()<n {return Err(invalid("SFTP 数据包不完整"));}
    let (head, tail)=wire.split_at(n); *wire=tail; Ok(head)
}
fn u32_at(w:&mut &[u8]) -> R<u32> {Ok(u32::from_be_bytes(take(w,4)?.try_into().unwrap()))}
fn string<'a>(w:&mut &'a [u8])->R<&'a [u8]> {let n=u32_at(w)? as usize;take(w,n)}
fn attrs(w:&mut &[u8])->R<(Option<u64>,Option<u32>,Option<u32>)> {
    let flags=u32_at(w)?;
    let size=if flags&1!=0 {Some(u64::from_be_bytes(take(w,8)?.try_into().unwrap()))}else{None};
    if flags&2!=0 {take(w,8)?;}
    let mode=if flags&4!=0 {Some(u32_at(w)?)}else{None};
    let mtime=if flags&8!=0 {take(w,4)?;Some(u32_at(w)?)}else{None};
    if flags&0x80000000!=0 { for _ in 0..u32_at(w)? {string(w)?;string(w)?;} }
    Ok((size,mode,mtime))
}
pub struct Sftp {child:Child, stdin:ChildStdin, stdout:ChildStdout, seq:u32}
impl Drop for Sftp {fn drop(&mut self) {let _=self.child.kill();let _=self.child.wait();}}
impl Sftp {
    pub fn new(target:&Target)->R<Self> {
        let mut child=target.ssh_child(true,"sftp").map_err(|e|invalid(&e))?;
        let mut s=Self{stdin:child.stdin.take().unwrap(),stdout:child.stdout.take().unwrap(),child,seq:0};
        s.send(1,&num(3))?;
        let (kind,buf)=s.packet().map_err(|_|invalid("SFTP 连接失败。请先打开 SSH 核对主机指纹，并配置密钥或 ssh-agent。"))?;
        if kind!=2 || u32_at(&mut buf.as_slice())?!=3 {return Err(invalid("需要 SFTP v3 服务"));}
        Ok(s)
    }
    fn send(&mut self,kind:u8,body:&[u8])->R<()> {
        self.stdin.write_all(&num((body.len()+1) as u32))?;self.stdin.write_all(&[kind])?;
        self.stdin.write_all(body)?;self.stdin.flush()
    }
    fn packet(&mut self)->R<(u8,Vec<u8>)>{
        let mut len=[0;4]; self.stdout.read_exact(&mut len)?;let n=u32::from_be_bytes(len) as usize;
        if !(1..=8*1024*1024).contains(&n){return Err(invalid("无效 SFTP 响应长度"));}
        let mut kind=[0];self.stdout.read_exact(&mut kind)?;let mut body=vec![0;n-1];self.stdout.read_exact(&mut body)?;Ok((kind[0],body))
    }
    fn request(&mut self,kind:u8,args:&[Vec<u8>])->R<(u8,Vec<u8>)>{
        self.seq=self.seq.wrapping_add(1);
        let mut msg=num(self.seq);for arg in args{msg.extend_from_slice(arg);}
        self.send(kind,&msg)?;let (reply,body)=self.packet()?;let mut w=body.as_slice();
        if u32_at(&mut w)?!=self.seq{return Err(invalid("SFTP 序号不匹配"));}
        if reply==101{
            let code=u32_at(&mut w)?;
            if code==1{return Ok((0,vec![]));}
            if code!=0{let info=String::from_utf8_lossy(string(&mut w)?);return Err(invalid(&format!("SFTP {code} · {info}")));}
        }
        Ok((reply,w.to_vec()))
    }
    fn expect(&mut self,op:u8,args:&[Vec<u8>],expected:u8)->R<Vec<u8>> {
        let (kind,b)=self.request(op,args)?; if kind!=expected{return Err(invalid("SFTP 响应类型错误"));}Ok(b)
    }
    pub fn list(&mut self,path:&str)->R<Value>{
        let real=self.expect(16,&[field(if path.is_empty(){b"."}else{path.as_bytes()})],104)?;
        let mut p=real.as_slice();if u32_at(&mut p)?!=1{return Err(invalid("路径解析失败"));}
        let dir=std::str::from_utf8(string(&mut p)?).map_err(|_|invalid("目录路径不是 UTF-8"))?.to_string();
        let h=self.expect(11,&[field(dir.as_bytes())],102)?;
        let mut entries=vec![];
        loop{
            let (kind,b)=self.request(12,std::slice::from_ref(&h))?; if kind==0{break;} if kind!=104{return Err(invalid("SFTP 目录响应错误"));}
            let mut w=b.as_slice();for _ in 0..u32_at(&mut w)?{
                let name=std::str::from_utf8(string(&mut w)?).map(str::to_owned).ok();string(&mut w)?;let (size,mode,mtime)=attrs(&mut w)?;
                if let Some(name)=name { if name!="." && name!=".." && !name.contains('/') {
                    let path=format!("{}/{}",dir.trim_end_matches('/'),name);
                    entries.push(json!({"name":name,"path":path,"size":size,"mtime":mtime,"type":if mode.unwrap_or(0)&0o170000==0o040000{"dir"}else{"file"}}));
                }}
            }
        }
        self.expect(4,&[h],101)?;
        let parent=if dir=="/"{None}else{Some(dir.rsplit_once('/').map(|x|if x.0.is_empty(){"/"}else{x.0}).unwrap_or("/"))};
        Ok(json!({"path":dir,"parent":parent,"entries":entries}))
    }
    pub fn download(&mut self,path:&str,out:&mut dyn Write,limit:Option<usize>)->R<bool>{
        let h=self.expect(3,&[field(path.as_bytes()),num(1),num(0)],102)?;let mut offset=0u64;
        loop{
            let max=limit.map_or(32768,|m|(m+1).saturating_sub(offset as usize).min(32768));
            if max==0{self.expect(4,&[h],101)?;return Ok(true);}
            let (kind,b)=self.request(5,&[h.clone(),offset.to_be_bytes().to_vec(),num(max as u32)])?;
            if kind==0{break;} if kind!=103{return Err(invalid("SFTP 文件响应错误"));}
            let bytes=string(&mut b.as_slice())?; if bytes.is_empty()||bytes.len()>max{return Err(invalid("无效文件块"));}
            out.write_all(bytes)?;offset+=bytes.len() as u64;
        }
        self.expect(4,&[h],101)?;Ok(false)
    }
    pub fn upload(&mut self,path:&str,input:&mut dyn Read)->R<()> {
        // EXCL keeps an existing remote file intact on retries.
        let h=self.expect(3,&[field(path.as_bytes()),num(2|8|32),num(0)],102)?;
        let result=(||->R<()>{
            let mut off=0u64;let mut buf=[0;32768];loop{let n=input.read(&mut buf)?;if n==0{break;}
                self.expect(6,&[h.clone(),off.to_be_bytes().to_vec(),field(&buf[..n])],101)?;off+=n as u64;}
            self.expect(4,std::slice::from_ref(&h),101)?;Ok(())
        })();
        if result.is_err(){let _=self.expect(4,&[h],101);let _=self.expect(13,&[field(path.as_bytes())],101);}result
    }
    pub fn change(&mut self,op:&str,path:&str,new:&str)->R<()>{
        let p=field(path.as_bytes());match op{
            "mkdir"=>self.expect(14,&[p,num(0)],101)?,
            "rename"=>self.expect(18,&[p,field(new.as_bytes())],101)?,
            "touch"=>{return self.upload(path,&mut io::empty());}
            _=>return Err(invalid("不支持的文件操作")),
        };Ok(())
    }
}
