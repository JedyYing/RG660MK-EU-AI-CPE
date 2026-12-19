"""Manual browser integration test. Sends only the fixed test questions."""
def main():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser=pw.chromium.launch(channel='chrome',headless=True)
        page=browser.new_page(viewport={'width':1360,'height':940})
        page.on('pageerror',lambda exc: print(str(exc)))
        page.goto('http://127.0.0.1:18098/', wait_until='domcontentloaded')
        page.locator('#localquestion').wait_for(timeout=10000)
        page.evaluate("""() => {
          window.times=[];
          const a=document.querySelector('#speedanswer');
          new MutationObserver(()=>{
            const text=a.textContent;
            if(text && text!=='正在生成…')requestAnimationFrame(()=>{
              if(a.textContent.startsWith(text))window.times.push([performance.now()-window.started,text]);
            });
          }).observe(a,{childList:true});
          document.querySelector('#speedtest').addEventListener('click',event=>{
            if(event.target.tagName==='BUTTON'){window.times=[];window.started=performance.now()}
          },true)
        }""")
        for name in ['发送','测短答','测原始回答','测短答','测原始回答']:
            if name=='发送':
                page.locator('#localquestion').fill('用一句话说明什么是边缘计算。')
            page.get_by_text(name,exact=True).click(timeout=10000)
            page.wait_for_function('document.querySelector("#speedmetrics").textContent.includes("收全")',timeout=30000)
            page.wait_for_timeout(60)
            changes=page.evaluate('window.times')
            print(name,'frames',len(changes),'first frame',changes[:1],page.locator('#speedmetrics').text_content(),page.locator('#speedanswer').text_content(),flush=True)
            assert len(changes)>1 and changes[0][1]!=changes[-1][1]
        browser.close()
if __name__=='__main__':main()
