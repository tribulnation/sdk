"""Self-contained injected-wallet setup page, packaged without a frontend toolchain."""


def render(account: str, nonce: str) -> str:
  """Render escaped account text and a response-specific CSP nonce."""
  return PAGE.replace('ACCOUNT_NAME', account).replace('CSP_NONCE', nonce)


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Connect EVEDEX</title>
<style nonce="CSP_NONCE">
body{margin:0;background:#f6f7f9;color:#182133;font:17px system-ui}
main{max-width:460px;margin:12vh auto;background:white;border:1px solid #e3e7ed;border-radius:16px;padding:36px}
small,details{color:#697383}h1{font-size:30px;margin:18px 0}p{line-height:1.55}
button{background:#244fc8;color:white;border:0;border-radius:8px;font:600 16px system-ui;padding:15px 24px;width:100%;margin:12px 0;cursor:pointer}
button:disabled{opacity:.6;cursor:default}details{font-size:14px;margin-top:22px}summary{cursor:pointer}
#wallet,#account{overflow-wrap:anywhere;font-size:14px}#status{white-space:pre-wrap}
@media(max-width:600px){main{margin:24px 12px;padding:24px}}
</style></head><body><main>
<small>TRIBULNATION · GATEWAY</small><h1>Connect EVEDEX</h1>
<p>Sign in with your owner wallet to connect this account’s private fills.</p>
<p id="account">ACCOUNT_NAME</p><p id="wallet"></p>
<button id="connect" disabled>Checking connection</button>
<p id="status" role="status" aria-live="polite"></p>
<small>Your private key stays in your wallet.</small>
<details><summary>What access does this grant?</summary>
<p>EVEDEX grants a renewable account session, including account settings access. Trading uses your configured One-Click key. Only the gateway stores the session.</p>
<p>The login message names EVEDEX. Review your wallet’s domain warning before signing; this page is served by your own gateway.</p>
</details></main>
<script nonce="CSP_NONCE">
const button=document.getElementById('connect'), status=document.getElementById('status');
let wallet=null, challenge=null;
const base=location.pathname.replace(/\\/$/,'');
async function call(path, body){
  const response=await fetch(base+path,{method:body?'POST':'GET',headers:body?{'Content-Type':'application/json'}:{},body:body?JSON.stringify(body):undefined,cache:'no-store'});
  if(!response.ok) throw new Error('Could not connect. Check the selected wallet, account configuration and gateway, then retry.');
  return response.json();
}
function connected(){button.disabled=true;button.textContent='Connected';status.textContent='You can close this page. The gateway refreshes your session automatically.';}
button.onclick=async()=>{
  button.disabled=true;status.textContent='';
  try{
    const provider=window.ethereum;
    if(!provider) throw new Error('Open this page in a browser with an Ethereum wallet extension.');
    if(!wallet){
      const addresses=await provider.request({method:'eth_requestAccounts'});
      wallet=addresses[0];
      challenge=await call('/challenge',{wallet});
      document.getElementById('wallet').textContent='Signing wallet: '+wallet;
      document.getElementById('account').append(document.createTextNode(' · Exchange wallet: '+challenge.account));
      button.textContent='Sign in to EVEDEX';
      status.textContent='Check the wallet address, then sign in.';
      button.disabled=false;
    }else{
      const chain='0x'+challenge.chainId.toString(16);
      if(await provider.request({method:'eth_chainId'})!==chain) await provider.request({method:'wallet_switchEthereumChain',params:[{chainId:chain}]});
      const addresses=await provider.request({method:'eth_accounts'});
      if(addresses[0]?.toLowerCase()!==wallet.toLowerCase()) throw new Error('Your selected wallet changed. Reload this page.');
      const bytes=new TextEncoder().encode(challenge.message);
      const hex='0x'+Array.from(bytes,x=>x.toString(16).padStart(2,'0')).join('');
      const signature=await provider.request({method:'personal_sign',params:[hex,wallet]});
      await call('/complete',{wallet,signature});connected();
    }
  }catch(error){
    status.textContent=error.code===4001?'Signing cancelled. Try again when ready.':(error.message||'Login failed. Reload and retry.');
    wallet=null;challenge=null;button.textContent='Connect wallet';button.disabled=false;
  }
};
call('/status').then(state=>{if(state.connected)connected();else{button.textContent='Connect wallet';button.disabled=false;}}).catch(()=>{status.textContent='Could not check the account. Reload this page to retry.';});
</script></body></html>"""
