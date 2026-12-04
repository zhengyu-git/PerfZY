(() => {
    "use strict";
    const el = id => document.getElementById(id);
    let initial = JSON.parse(el("record").textContent);
    el("record").textContent = "";
    const layout = document.documentElement.cloneNode(true);
    let dispose = () => {};
    function mount(record) {
        dispose();
        document.querySelector("main").replaceWith(layout.querySelector("main").cloneNode(true));
        openViewer(record);
    }
    async function readReport(file) {
        if (!/\.html?$/i.test(file.name))
            throw new Error("这里可以打开 PerfZY 离线 HTML。原始 trace 请在 PerfZY 的「深度分析 → 打开跟踪文件」中选择。");
        const html = await file.text(), tag = '<script type="application/json" id="record">';
        const start = html.indexOf(tag), end = html.indexOf("<"+"/script>", start + tag.length);
        if (start < 0 || end < 0) throw new Error("这份 HTML 没有 PerfZY 深度分析数据。");
        const record = JSON.parse(html.slice(start + tag.length, end));
        if (record?.version !== 1 || !["frames","events","threads","names","states","frequencies","shots","notes"].every(k => Array.isArray(record[k])) ||
            !record.metrics || typeof record.metrics !== "object") throw new Error("无法识别这份报告的数据格式。");
        return record;
    }
    function openViewer(data) {
    const listeners = new AbortController(), opts = {signal:listeners.signal};
    let resize, statusTimer, loadRequest = 0;
    const statusObserver = new MutationObserver(() => {
        clearTimeout(statusTimer);
        if (el("status").value) statusTimer = setTimeout(() => { el("status").value = ""; }, 6500);
    });
    statusObserver.observe(el("status"), {childList:true,subtree:true,characterData:true});
    dispose = () => { listeners.abort(); statusObserver.disconnect(); clearTimeout(statusTimer); cancelAnimationFrame(resize); };
    async function loadFile(file) {
        if (!file) return;
        const request = ++loadRequest;
        el("status").value = "正在读取 " + file.name + "…";
        try {
            const record = await readReport(file);
            if (request !== loadRequest || listeners.signal.aborted) return;
            try { mount(record); }
            catch (error) { mount(data); throw error; }
            window.scrollTo(0, 0);
        } catch (error) { el("status").value = error.message || String(error); }
    }
    el("openFile").onclick = () => el("reportFile").click();
    el("reportFile").onchange = e => { const file = e.target.files[0]; e.target.value = ""; loadFile(file); };
    document.addEventListener("dragover", e => {
        if (e.dataTransfer.types.includes("Files")) { e.preventDefault(); document.body.classList.add("dropping"); }
    }, opts);
    document.addEventListener("dragleave", e => { if (!e.relatedTarget) document.body.classList.remove("dropping"); }, opts);
    document.addEventListener("drop", e => {
        document.body.classList.remove("dropping");
        if (e.dataTransfer.files.length) { e.preventDefault(); loadFile(e.dataTransfer.files[0]); }
    }, opts);
    data.stacks ||= [];
    data.renderFrames ||= [];
    document.title = data.title + " · PerfZY 深度分析";
    el("title").textContent = data.title;
    el("source").textContent = data.source;
    el("notes").textContent = data.notes.join(" ");
    const fmt = (value, digits = 2) => Number(value).toFixed(digits);
    const overlap = (s, e, range) => Math.max(0, Math.min(e, range[1]) - Math.max(s, range[0]));
    const intersects = (row, range) => row[0] < range[1] && row[1] > range[0];
    const threadLabel = id => data.threads[id]?.[1] || "—";
    const fmtRange = (r, origin = timeOrigin) => fmt((r[0]-origin)/1000,3) + " – " + fmt((r[1]-origin)/1000,3) + " s";
    const byThread = new Map(), statesByThread = new Map(), byCore = new Map(), freqByCore = new Map();
    const stacksByThread = new Map();
    function append(map, key, value) {
        if (!map.has(key)) map.set(key, []);
        map.get(key).push(value);
    }
    let low = Infinity, high = -Infinity;
    function bounds(s, e) { low = Math.min(low, s); high = Math.max(high, e); }
    for (const row of data.frames) bounds(row[0], row[1]);
    for (const row of data.renderFrames) bounds(row[0], row[1]);
    for (const row of data.stacks) { bounds(row[0], row[0]); append(stacksByThread, row[1], row); }
    for (let i = 0; i < data.events.length; ++i) {
        const row = data.events[i];
        bounds(row[0], row[1]);
        append(byThread, row[2], i);
    }
    for (const row of data.states) {
        bounds(row[0], row[1]);
        append(statesByThread, row[2], row);
        if (row[4] >= 0) append(byCore, row[4], row);
    }
    for (const row of data.frequencies) { bounds(row[0], row[0]); append(freqByCore, row[1], row); }
    for (const rows of Object.values(data.metrics)) for (const row of rows) bounds(row[0], row[0]);
    if (!Number.isFinite(low) && !data.window) throw new Error("这份记录没有可定位的时间数据。");
    const full = data.window || [low, Math.max(low + 0.001, high)];
    const timeOrigin = Number.isFinite(data.timeOrigin) ? data.timeOrigin : full[0];
    const scenes = (data.scenes || []).filter(s => Array.isArray(s) && typeof s[0] === "string" &&
        Number.isFinite(s[1]) && Number.isFinite(s[2]) && s[1] < s[2] && s[1] >= full[0] && s[2] <= full[1]);
    let range = full.slice(), left = null, right = null, focusedFrame = null, focusEvent = -1;
    let activeThread = -1, sort = "total", descending = true, limit = 200, drag = null;
    let reference = null, referenceIndex = null;
    let focusedLabel = data.frameLabel;
    const watch = new Set(), seriesCache = new Map();
    let sortedRows = [], selectedKeys = new Set(), anchorKey = null;
    let parentIndex = new Int32Array(data.events.length).fill(-1);
    const pins = new Set(), enabled = new Set(), collapsedGroups = new Set(), deepThreads = new Set();
    let allThreads = false, pane = "timeline", listPage = 0, pickedItem = null;
    const history = [];
    const threadOrder = data.threads.map((_, id) => id);
    if (data.threads.some(row => row[2])) threadOrder.sort((a,b) =>
        Number(data.threads[a][2] || Infinity) - Number(data.threads[b][2] || Infinity) || a-b);
    const mainFrames = data.frames.length ? data.frames : data.renderFrames;
    const mainLabel = data.frames.length ? data.frameLabel : "UE 渲染帧";
    const duration = row => row[1] - row[0];
    const frameMean = mainFrames.reduce((n, f) => n + duration(f), 0) / (mainFrames.length || 1);
    const endsByThread = new Map();
    function indexParents(record, threadMap, parents, endIndex) {
      for (const [tid, indices] of threadMap) {
        indices.sort((a, b) => {
            const x = record.events[a], y = record.events[b];
            return x[0] - y[0] || x[4] - y[4] || y[1] - x[1];
        });
        const stack = [], ends = endIndex && new Float64Array(indices.length);
        let index = 0, lastEnd = -Infinity;
        for (const i of indices) {
            const event = record.events[i];
            if (ends) ends[index++] = lastEnd = Math.max(lastEnd, event[1]);
            while (stack.length) {
                const previous = record.events[stack[stack.length - 1]];
                if (previous[4] < event[4] && event[1] <= previous[1] + 0.00002) break;
                stack.pop();
            }
            if (stack.length && record.events[stack[stack.length-1]][4] + 1 === event[4])
                parents[i] = stack[stack.length - 1];
            stack.push(i);
        }
        if (ends) endIndex.set(tid, ends);
    }
    }
    indexParents(data, byThread, parentIndex, endsByThread);
    // Starts are sorted and ends are prefix maxima, so long nested parents survive a seek.
    function visitEvents(tid, interval, visit) {
        const ids = byThread.get(tid);
        if (!ids) return;
        const ends = endsByThread.get(tid);
        let lo = 0, hi = ids.length;
        while (lo < hi) { const mid = (lo+hi)>>>1; if (ends[mid] <= interval[0]) lo=mid+1; else hi=mid; }
        for (let pos = lo; pos < ids.length; ++pos) {
            const id = ids[pos], row = data.events[id];
            if (row[0] >= interval[1]) break;
            if (row[1] > interval[0]) visit(row, id);
        }
    }
    function option(select, value, label) {
        const o = document.createElement("option"); o.value = value; o.textContent = label; select.append(o);
    }
    option(el("thread"), "-1", "全部线程");
    data.threads.forEach(([identity, label], i) => option(el("thread"), i, label + " · " + identity));
    function matchingNames() {
        const prefix = el("overviewEvent").value.toLocaleLowerCase();
        const options = el("eventNames"); options.replaceChildren();
        for (const name of data.names) {
            if (name.toLocaleLowerCase().includes(prefix)) option(options, name, name);
            if (options.childElementCount >= 100) break;
        }
    }
    matchingNames();
    for (const [key, title, available] of [
        ["frames", "帧区间", mainFrames.length], ["cpu", "CPU 调度与频率", byCore.size || freqByCore.size],
        ["threads", "线程与调用层级", byThread.size || statesByThread.size || stacksByThread.size], ["metrics", "进程资源", Object.keys(data.metrics).length]
    ]) {
        if (!available) continue;
        enabled.add(key);
        const label = document.createElement("label"), input = document.createElement("input");
        input.type = "checkbox"; input.checked = true; input.dataset.track = key;
        input.onchange = () => { if (input.checked) enabled.add(key); else enabled.delete(key); drawTracks(); };
        label.append(input, title); el("trackChoices").append(label);
    }
    function canvasContext(canvas, height) {
        const w = Math.max(1, canvas.clientWidth), dpr = window.devicePixelRatio || 1;
        canvas.style.height = height + "px"; canvas.width = Math.round(w * dpr); canvas.height = Math.round(height * dpr);
        const ctx = canvas.getContext("2d"); ctx.scale(dpr, dpr); ctx.font = "11px Arial, sans-serif"; return [ctx, w];
    }
    const colors = ["#247c78","#b17441","#6c75af","#ac6684","#538247","#5188a6","#9b7953","#5b789f"];
    const eventColor = id => colors[Math.abs(id) % colors.length];
    function block(ctx, x, y, width, height, color, label) {
        const right=Math.min(ctx.canvas.clientWidth, x+Math.max(.65,width));
        x=Math.max(0,x);width=right-x;
        if(width<=0)return;
        ctx.fillStyle = color; ctx.fillRect(x, y, Math.max(.65, width), height);
        if (label && width > 28) {
            ctx.save(); ctx.beginPath(); ctx.rect(x + 2, y, width - 3, height); ctx.clip();
            ctx.fillStyle = "#fff"; ctx.fillText(label, x + 3, y + height - 3); ctx.restore();
        }
    }
    function largest(rows, within, accept) {
        let result = null, duration = -1;
        for (const row of rows) {
            if (!accept(row) || row[0] < within[0] - 1e-6 || row[1] > within[1] + 1e-6) continue;
            if (row[1] - row[0] > duration) { result = row; duration = row[1] - row[0]; }
        }
        return result;
    }
    const allMax = largest(mainFrames, full, () => true);
    const runTotals = new Map();
    for (const row of data.states) {
        if (row[3] !== "Running" || String(data.threads[row[2]][0]).startsWith("idle:")) continue;
        const item = runTotals.get(row[2]) || {thread:row[2], row, total:0};
        item.total += duration(row);
        if (duration(row) > duration(item.row)) item.row = row;
        runTotals.set(row[2], item);
    }
    const metricNames = Object.keys(data.metrics).filter(name => data.metrics[name].length);
    const rankedFrames = [...mainFrames].sort((a,b) => duration(b)-duration(a) || a[0]-b[0]);
    let items = [], kind;
    if (mainFrames.length) kind = "frames";
    else if (runTotals.size) { kind = "runs"; items = [...runTotals.values()].sort((a,b) => b.total-a.total); }
    else if (data.events.length) {
        kind = "events";
        for (const [thread, ids] of byThread) {
            let longest = data.events[ids[0]];
            for (const id of ids) if (duration(data.events[id]) > duration(longest)) longest = data.events[id];
            items.push({thread, row:longest, total:duration(longest)});
        }
        items.sort((a,b) => b.total-a.total);
    } else {
        kind = "points";
        for (const name of metricNames) for (const [t,value] of data.metrics[name]) items.push({t,label:name,value:fmt(value)});
        for (const [t,core,khz] of data.frequencies) items.push({t,label:"CPU "+core+" 频率",value:fmt(khz/1000)+" MHz"});
        for (const [t,tid,stack] of data.stacks) items.push({t,thread:tid,label:threadLabel(tid),value:stack.join(" ← ")});
        if (!items.length) for (const row of data.states) items.push({t:row[0],thread:row[2],row,label:threadLabel(row[2]),value:row[3]});
        items.sort((a,b) => a.t-b.t);
    }
    const pageSize = 8;
    const pointTime = t => fmt((t-timeOrigin)/1000,3)+" s";
    const countText = n => n.toLocaleString("zh-CN");
    function summaryValue(name, value) {
        const entry = document.createElement("span"), strong = document.createElement("strong");
        strong.textContent = value; entry.append(name,strong); el("summary").append(entry);
    }
    summaryValue("录制时长",fmt(duration(full)/1000,2)+" s");
    if (kind === "frames") {
        summaryValue(mainLabel,countText(mainFrames.length)+" 帧");
        summaryValue("平均帧耗时",fmt(frameMean)+" ms"); summaryValue("最慢帧",fmt(duration(rankedFrames[0]))+" ms");
    } else {
        if (runTotals.size) summaryValue("有运行记录的线程",countText(runTotals.size));
        if (byCore.size) summaryValue("CPU 核",String(byCore.size));
        if (data.events.length) summaryValue("计时事件",countText(data.events.length));
        if (kind === "points") summaryValue("采样点",countText(items.length));
    }
    const hasFrames = kind === "frames";
    el("rankTitle").textContent = {frames:"帧列表",runs:"线程运行排行",events:"最长线程事件",points:"采样点"}[kind];
    el("rankCount").textContent = countText(hasFrames?mainFrames.length:items.length)+(hasFrames?" 帧":" 项");
    el("frameFind").hidden = !hasFrames;
    option(el("rankOrder"),"cost",hasFrames?"按帧耗时排序":kind==="runs"?"按累计运行时长":kind==="events"?"按单次事件耗时":"按采样时间");
    if (hasFrames) option(el("rankOrder"),"time","按出现时间排序");
    el("rankOrder").hidden = !hasFrames;
    el("watchTools").hidden = !data.names.length;
    el("tools").querySelector("summary").textContent = data.names.length?"关注事件与场景标记":"场景标记";
    el("overviewTitle").textContent = hasFrames?"全程帧耗时":byCore.size?"全程 CPU 调度":kind==="events"?"全程计时事件":"全程采样";
    const overviewHint = hasFrames?"点击图中一帧直接放大，也可拖动框选。":"点击定位附近区间，也可拖动框选。";
    el("hover").textContent = overviewHint;
    const ranking = () => hasFrames ? (el("rankOrder").value==="time"?mainFrames:rankedFrames) : items;
    function drawRank() {
        const list = ranking(), pages = Math.max(1,Math.ceil(list.length/pageSize));
        listPage = Math.max(0,Math.min(pages-1,listPage));
        const box = el("rankList"); box.replaceChildren();
        if (!list.length) box.textContent="这个选区没有帧或采样点。";
        for (const item of list.slice(listPage*pageSize,(listPage+1)*pageSize)) {
            const button = document.createElement("button"), title=document.createElement("b"),
                cost=document.createElement("span"), detail=document.createElement("small");
            button.className="rank-row"; cost.className="cost";
            if (hasFrames) {
                title.textContent="帧 #"+item[2];cost.textContent=fmt(duration(item))+" ms";detail.textContent=pointTime(item[0]);
            } else if (kind==="runs" || kind==="events") {
                title.textContent=threadLabel(item.thread);cost.textContent=fmt(item.total)+" ms";
                detail.textContent=kind==="runs"?"累计运行 · TID "+data.threads[item.thread][0]:data.names[item.row[3]];
            } else {
                title.textContent=item.label;cost.textContent=pointTime(item.t);detail.textContent=item.value;
            }
            button.title=[title.textContent,cost.textContent,detail.textContent].join(" · ");
            button.setAttribute("aria-pressed",String(hasFrames?item===focusedFrame:item===pickedItem));
            button.append(title,cost,detail); button.onclick=()=>locateItem(item); box.append(button);
        }
        el("rankFoot").hidden=pages===1; el("rankPage").textContent=(listPage+1)+" / "+pages;
        el("rankPrev").disabled=!listPage;el("rankNext").disabled=listPage===pages-1;
    }
    function locateItem(item) {
        if (hasFrames) chooseFrame(item,true,mainLabel);
        else {
            remember();focusedFrame=null;pickedItem=item;activeThread=item.thread??-1;el("thread").value=String(activeThread);
            if (item.row) setRange(item.row[0],item.row[1],false);
            else setWindow(item.t,Math.min(1000,duration(full)),false);
        }
        if(matchMedia("(max-width:760px)").matches)el("focusTitle").scrollIntoView({block:"start"});
    }
    el("rankPrev").onclick=()=>{listPage--;drawRank();};el("rankNext").onclick=()=>{listPage++;drawRank();};
    el("rankOrder").onchange=()=>{listPage=0;drawRank();};
    el("frameFind").onsubmit=e=>{
        e.preventDefault();const id=el("frameJump").value.trim(), frame=mainFrames.find(f=>String(f[2])===id);
        if(frame) chooseFrame(frame,true,mainLabel);else el("status").value="这份记录中没有帧号 "+id+"。";
    };
    let overviewCache = null;
    function drawOverview() {
        const canvas = el("overview"), [ctx, w] = canvasContext(canvas, 70);
        const x = t => (t - full[0]) / (full[1]-full[0]) * w;
        const bins = Math.max(1, Math.floor(w)), heights = new Float64Array(bins);
        const bin = t => Math.min(bins - 1, Math.max(0, Math.floor(x(t))));
        const baseHeight=48;
        function series(painter,rows, color, accept) {
            heights.fill(0); let max = 0;
            for (const row of rows) {
                if (!accept(row)) continue;
                const k = bin((row[0]+row[1])/2), cost = row[1]-row[0];
                if (cost >= heights[k]) heights[k] = cost;
                max = Math.max(max,cost);
            }
            painter.fillStyle=color;
            if (max) heights.forEach((v, i) => { if (v) painter.fillRect(i,baseHeight-v/max*42,2,Math.max(2,v/max*42)); });
        }
        if (!overviewCache || overviewCache.width!==canvas.width || overviewCache.height!==canvas.height) {
          overviewCache=document.createElement("canvas");overviewCache.width=canvas.width;overviewCache.height=canvas.height;
          const base=overviewCache.getContext("2d");base.scale(canvas.width/w,canvas.height/70);
          base.fillStyle="#eef5f3";base.fillRect(0,0,w,baseHeight+2);
          if (hasFrames) series(base,mainFrames,"#338a79",()=>true);
          else if (byCore.size > 0) {
            const lane = (baseHeight-2)/byCore.size;
            let line = 0;
            for (const runs of byCore.values()) {
                const busy = new Float64Array(bins);
                for (const row of runs) {
                    if (String(data.threads[row[2]][0]).startsWith("idle:")) continue;
                    for (let j=bin(row[0]); j<=bin(row[1]); j++) {
                        const a = full[0]+j*(full[1]-full[0])/bins, b = a+(full[1]-full[0])/bins;
                        busy[j] += overlap(row[0],row[1],[a,b])/(b-a);
                    }
                }
                busy.forEach((v,j)=>{base.fillStyle="rgba(20,110,101,"+Math.min(1,v)+")";base.fillRect(j,2+lane*line,1,Math.max(1,lane-.3));});
                line++;
            }
          } else if (kind==="events") series(base,data.events,"#53829a",()=>true);
          else {base.fillStyle="#447ca1";for(const item of items)base.fillRect(x(item.t),12,2,32);}
        }
        ctx.drawImage(overviewCache,0,0,w,70);
        for (const id of watch) {
            if (data.frames.length) {
                const values = frameSeries(id).values;
                let peak = 0;
                for (const value of values) peak = Math.max(peak, value);
                if (!peak) continue;
                ctx.beginPath(); ctx.strokeStyle = eventColor(id);
                data.frames.forEach((f,i)=>{const px=x((f[0]+f[1])/2),py=baseHeight-values[i]/peak*42;
                    if(i)ctx.lineTo(px,py);else ctx.moveTo(px,py);});ctx.stroke();
            } else series(ctx,data.events,eventColor(id),row=>row[3]===id && (activeThread<0||row[2]===activeThread));
        }
        ctx.fillStyle="rgba(26,75,106,.12)";
        ctx.fillRect(0,0,Math.max(0,x(range[0])),50); ctx.fillRect(x(range[1]),0,w-x(range[1]),50);
        ctx.strokeStyle="#17665e";ctx.lineWidth=2;ctx.strokeRect(Math.max(1,x(range[0])),1,Math.max(2,Math.min(w-2,x(range[1])-x(range[0]))),48);
        ctx.fillStyle="#52676b";
        for(let i=0;i<=4;i++){const label=pointTime(full[0]+duration(full)*i/4);
            ctx.fillText(label,Math.max(1,Math.min(w-ctx.measureText(label).width-1,w*i/4-ctx.measureText(label).width/2)),65);}
        el("range").value="选区 "+fmtRange(range)+"  ·  "+fmt(duration(range))+" ms";
    }
    function frameUnder(t, frames=data.frames) {
        let lo=0,hi=frames.length;
        while(lo<hi){const mid=(lo+hi)>>1;if(frames[mid][0]<=t) lo=mid+1; else hi=mid;}
        const frame=frames[lo-1];return frame && frame[1]>=t ? frame : null;
    }
    function frameSeries(id) {
        const key=activeThread+"/"+id;
        if(seriesCache.has(key))return seriesCache.get(key);
        const frames=data.frames, values=new Float64Array(frames.length);
        for(const e of data.events){
            if(e[3]!==id || (activeThread>=0&&e[2]!==activeThread))continue;
            let lo=0,hi=frames.length;
            while(lo<hi){const mid=(lo+hi)>>1;if(frames[mid][1]<=e[0])lo=mid+1;else hi=mid;}
            for(let i=lo;i<frames.length&&frames[i][0]<e[1];i++)values[i]+=overlap(e[0],e[1],frames[i]);
        }
        const row={values,mean:values.reduce((a,b)=>a+b,0)/(values.length||1)};seriesCache.set(key,row);return row;
    }
    function drawWatch() {
        el("watchList").replaceChildren();
        for(const id of watch){
            const button=document.createElement("button");
            button.textContent=data.names[id]+" ×";button.title="移除此事件";button.style.borderColor=eventColor(id);
            button.onclick=()=>{watch.delete(id);if(focusEvent===id){focusEvent=-1;el("overviewEvent").value="";}drawWatch();drawOverview();el("maxEvent").disabled=focusEvent<0;};
            el("watchList").append(button);
        }
    }
    function remember() {
        const last=history[history.length-1];
        if(last && last.range[0]===range[0] && last.range[1]===range[1] && last.thread===activeThread && last.frame===focusedFrame)return;
        history.push({range:range.slice(),frame:focusedFrame,label:focusedLabel,thread:activeThread,item:pickedItem});
        if(history.length>64)history.shift();
    }
    function setRange(start, end, push=true) {
        if(push)remember();
        range=[Math.max(full[0], Math.min(start,end)), Math.min(full[1], Math.max(start,end))];
        if(range[0]>=range[1]) range=full.slice();
        if(focusedFrame && (focusedFrame[0]!==range[0]||focusedFrame[1]!==range[1]))focusedFrame=null;
        limit=200; selectedKeys.clear(); anchorKey=null; el("relations").hidden=true; refresh();
    }
    function setWindow(center, length, push=true) {
        const span=Math.min(duration(full),Math.max(.001,length));
        const start=Math.max(full[0],Math.min(full[1]-span,center-span/2));setRange(start,start+span,push);
    }
    function chooseFrame(frame, zoom, label=mainLabel) {
        if (!frame) return;
        remember();
        focusedFrame=frame;focusedLabel=label;
        const position=ranking().indexOf(frame);
        if(position>=0)listPage=Math.floor(position/pageSize);
        if (zoom) setRange(frame[0], frame[1], false); else refresh();
    }
    function frameTrack() {return focusedFrame && focusedLabel==="UE 渲染帧"?data.renderFrames:mainFrames;}
    function adjacent(step) {
        const frames=frameTrack();
        if(!frames.length)return null;
        if(focusedFrame)return frames[frames.indexOf(focusedFrame)+step]||null;
        return step>0 ? frames.find(f=>f[0]>=range[0]) : frames.findLast(f=>f[1]<=range[1]);
    }
    function stepFrame(step) {
        if(hasFrames)chooseFrame(adjacent(step),true,focusedFrame?focusedLabel:mainLabel);
        else setWindow((range[0]+range[1])/2+step*duration(range)*.8,duration(range));
    }
    el("prevFrame").onclick=()=>stepFrame(-1);el("nextFrame").onclick=()=>stepFrame(1);
    el("backRange").onclick=()=>{
        const last=history.pop();if(!last)return;
        focusedFrame=last.frame;focusedLabel=last.label;pickedItem=last.item;activeThread=last.thread;
        el("thread").value=String(activeThread);setRange(...last.range,false);
    };
    el("zoomIn").onclick=()=>setWindow((range[0]+range[1])/2,duration(range)/2);
    el("zoomOut").onclick=()=>setWindow((range[0]+range[1])/2,duration(range)*2);
    function timeAt(canvas, event, r) {
        const box=canvas.getBoundingClientRect();
        return r[0]+Math.max(0,Math.min(1,(event.clientX-box.left)/box.width))*(r[1]-r[0]);
    }
    const overview=el("overview");
    overview.onpointerdown=e=>{
        if(e.button!==0) return;
        const t=timeAt(overview,e,full),tol=7*(full[1]-full[0])/overview.clientWidth;
        const partial=range[0]>full[0]||range[1]<full[1];
        let mode="new";
        if(partial && Math.abs(t-range[0])<tol) mode="left";
        else if(partial && Math.abs(t-range[1])<tol) mode="right";
        else if(partial && t>range[0] && t<range[1] && !e.shiftKey) mode="move";
        drag={t,origin:range.slice(),mode,px:e.clientX}; overview.setPointerCapture(e.pointerId);
    };
    overview.onpointermove=e=>{
        const t=timeAt(overview,e,full);
        if(!drag) {
            const f=frameUnder(t,mainFrames);
            el("hover").textContent=f ? mainLabel+" #"+f[2]+" · "+fmt(duration(f))+" ms · 与均值相差 "+fmt(duration(f)-frameMean)+" ms"
              : pointTime(t)+" · "+overviewHint;
            if(f && watch.size && data.frames.length){
                const index=data.frames.indexOf(f);
                for(const id of watch){const s=frameSeries(id),v=s.values[index];
                    el("hover").textContent+="　"+data.names[id]+" "+fmt(v)+" ms（距均值 "+fmt(v-s.mean)+" ms）";}
            }
            return;
        }
        if(Math.abs(e.clientX-drag.px)<3) return;
        let a=drag.t,b=t;
        if(drag.mode==="left") b=drag.origin[1];
        if(drag.mode==="left") a=t;
        if(drag.mode==="right") a=drag.origin[0];
        if(drag.mode==="move") {
            const offset=Math.max(full[0]-drag.origin[0],Math.min(full[1]-drag.origin[1],t-drag.t));
            a=drag.origin[0]+offset;b=drag.origin[1]+offset;
        }
        if(Math.abs(a-b)>0.00001){range=[Math.min(a,b),Math.max(a,b)];drawOverview();}
    };
    overview.onpointerup=e=>{
        if(!drag) return;
        const old=drag;drag=null;
        if(Math.abs(e.clientX-old.px)<3) {
            const frame=frameUnder(old.t,mainFrames);
            if(frame)chooseFrame(frame,true);
            else setWindow(old.t,Math.min(duration(range),duration(full)/10));
        } else {const next=range.slice();range=old.origin;setRange(...next);}
    };
    overview.onpointerleave=()=>{if(!drag)el("hover").textContent=overviewHint;};
    overview.onpointercancel=()=>{if(drag){range=drag.origin;drag=null;refresh();}};

    function newTrack(key,label,height,paint,hit,click,dbl,dblAt,expand) {
        const row=document.createElement("div"),name=document.createElement("div"),pin=document.createElement("button");
        row.className="trackrow";name.className="trackname";name.title=label;pin.className="pin";
        pin.textContent=pins.has(key)?"取消置顶":"置顶";pin.onclick=()=>{if(pins.has(key))pins.delete(key);else pins.add(key);drawTracks();};
        const caption=document.createElement("span");caption.className="tracklabel";caption.textContent=label;
        name.append(caption);
        if(dbl)caption.ondblclick=dbl;
        if(expand){const toggle=document.createElement("button");toggle.textContent=expand.title;
            toggle.setAttribute("aria-expanded",String(expand.open));toggle.onclick=expand.toggle;name.append(toggle);}
        pin.title="置顶或取消置顶 "+label;name.append(pin);row.append(name);
        const canvas=document.createElement("canvas");row.append(canvas);
        const holder=el("tracks");
        if(pins.has(key)){row.dataset.pinned="1";holder.insertBefore(row,holder.querySelector(":scope > :not([data-pinned])"));}
        else holder.append(row);
        const [ctx,w]=canvasContext(canvas,height);
        const x=t=>(t-range[0])/(range[1]-range[0])*w;
        paint(ctx,w,x);
        let pressed=null, dragged=false;
        canvas.style.touchAction="none";
        canvas.onpointerdown=e=>{
            if(e.button!==0)return;
            pressed={x:e.clientX,time:timeAt(canvas,e,range),window:range.slice()};dragged=false;
            canvas.setPointerCapture(e.pointerId);
        };
        canvas.onpointerup=e=>{
            if(!pressed)return;
            const anchor=pressed;pressed=null;
            if(Math.abs(e.clientX-anchor.x)>4){
                dragged=true;setRange(anchor.time,timeAt(canvas,e,anchor.window));
            }
        };
        canvas.onpointercancel=()=>{pressed=null;dragged=false;};
        if(hit)canvas.onmousemove=e=>{
            const value=hit(timeAt(canvas,e,range),e.offsetY)||"";
            canvas.title=value;el("trackReadout").textContent=value?label+" · "+value:trackHint;
        };
        canvas.onmouseleave=()=>{el("trackReadout").textContent=trackHint;};
        if(click)canvas.onclick=e=>{if(!dragged)click(timeAt(canvas,e,range),e.offsetY);};
        if(dblAt)canvas.ondblclick=e=>dblAt(timeAt(canvas,e,range));
    }
    const shortList = 5, shortDepth=3;
    const trackHint="拖动框选区间，Ctrl + 滚轮可围绕指针缩放。"+(data.events.length?"点击彩色事件查看调用耗时。":"");
    el("trackReadout").textContent=trackHint;
    el("tracks").addEventListener("wheel",e=>{
        if(!e.ctrlKey||e.target.tagName!=="CANVAS"||!e.deltaY)return;
        e.preventDefault();const t=timeAt(e.target,e,range),fraction=(t-range[0])/duration(range);
        const span=Math.min(duration(full),Math.max(.001,duration(range)*(e.deltaY<0?.7:1/.7)));
        setWindow(t+(.5-fraction)*span,span);
    },{passive:false,signal:listeners.signal});
    function threadPriority(id) {
        const label=threadLabel(id);
        if (/^(GameThread|Main Thread|UnityMain|Main)$/i.test(label))return 0;
        if (/^(Render(ing)?Thread|UnityGfxDeviceWorker|GfxDeviceWorker)/i.test(label))return 1;
        if (/^RHIThread/i.test(label))return 2;
        return 3;
    }
    const preferredThreads=[...threadOrder].sort((a,b)=>threadPriority(a)-threadPriority(b) ||
        (runTotals.get(b)?.total||0)-(runTotals.get(a)?.total||0) ||
        (byThread.get(b)?.length||0)-(byThread.get(a)?.length||0) || a-b);
    const stateColors={Running:"#2f8566",Runnable:"#b8833f",Sleep:"#7d8c99",Uninterruptible:"#9c6076"};
    const stateNames={Running:"运行",Runnable:"就绪",Sleep:"睡眠",Uninterruptible:"不可中断等待"};
    const recordedStates=new Set();
    for(const row of data.states)recordedStates.add(row[3]);
    for (const [name,color] of Object.entries(stateColors)) if(recordedStates.has(name)){
        const label=document.createElement("span"),swatch=document.createElement("i");swatch.style.background=color;
        label.append(swatch,stateNames[name]);el("legend").append(label);
    }
    el("legend").hidden=!el("legend").childElementCount;
    el("moreThreads").onclick=()=>{allThreads=!allThreads;drawTracks();};
    function drawTracks() {
        const box=el("tracks");box.replaceChildren();
        const ticks=el("ticks");ticks.replaceChildren();
        const localAxis=duration(range)<1000;
        el("axisTitle").textContent=localAxis?"距选区起点":"距录制起点";
        for(let i=0;i<=4;i++){const tick=document.createElement("span");
            tick.textContent=localAxis?fmt(duration(range)*i/4,duration(range)<1?3:2)+" ms":pointTime(range[0]+duration(range)*i/4);
            ticks.append(tick);}
        if(enabled.has("frames")&&data.frames.length) newTrack("frames",data.frameLabel,23,(ctx,w,x)=>{
            for(const f of data.frames){if(!intersects(f,range))continue;block(ctx,x(f[0]),2,x(f[1])-x(f[0])-0.4,17,
                f===focusedFrame?"#a04d53":eventColor(f[2]),String(f[2]));}
        },t=>{const f=frameUnder(t);return f?data.frameLabel+" #"+f[2]+" · "+fmt(f[1]-f[0])+" ms":"";},t=>chooseFrame(frameUnder(t),true,data.frameLabel));
        if(enabled.has("frames")&&data.renderFrames.length)newTrack("renderframes","UE 渲染帧",23,(ctx,w,x)=>{
            for(const f of data.renderFrames)if(intersects(f,range))block(ctx,x(f[0]),2,x(f[1])-x(f[0])-.4,17,eventColor(f[2]),String(f[2]));
        },t=>{const f=frameUnder(t,data.renderFrames);return f?"UE 渲染帧 #"+f[2]+" · "+fmt(f[1]-f[0])+" ms":"";},
        t=>chooseFrame(frameUnder(t,data.renderFrames),true,"UE 渲染帧"));
        if(enabled.has("cpu")) for(const core of [...new Set([...byCore.keys(),...freqByCore.keys()])].sort((a,b)=>a-b)){
            const runs=byCore.get(core)||[], freqs=freqByCore.get(core)||[],cpu="CPU "+core;
            newTrack("cpu"+core,cpu, freqs.length?40:22,(ctx,w,x)=>{
                for(const r of runs){
                    if(!intersects(r,range))continue;
                    const idle=String(data.threads[r[2]][0]).startsWith("idle:");
                    block(ctx,x(r[0]),1,x(r[1])-x(r[0]),17,idle?"#c9d3d9":activeThread<0||activeThread===r[2]?eventColor(r[2]):"#d1d9dd",threadLabel(r[2]));
                }
                if(freqs.length){const max=freqs.reduce((v,r)=>Math.max(v,r[2]),1);ctx.strokeStyle="#b07133";ctx.beginPath();
                    let last=null;
                    for(const f of freqs){if(f[0]<range[0]){last=f;continue;}if(f[0]>range[1])break;
                        if(last){ctx.moveTo(Math.max(0,x(last[0])),38-last[2]/max*16);ctx.lineTo(x(f[0]),38-last[2]/max*16);}
                        last=f;
                    }
                    if(last){ctx.moveTo(Math.max(0,x(last[0])),38-last[2]/max*16);ctx.lineTo(w,38-last[2]/max*16);}ctx.stroke();
                }
            },t=>{const r=runs.find(r=>r[0]<=t&&t<r[1]);const f=freqs.findLast(q=>q[0]<=t);
                return [cpu,r?threadLabel(r[2]):"",f?fmt(f[2]/1000)+" MHz":""].filter(Boolean).join(" · ");},
            null,null,t=>{const r=runs.find(row=>row[0]<=t&&t<row[1]);if(!r)return;
                activeThread=activeThread===r[2]?-1:r[2];el("thread").value=String(activeThread);refresh();});
        }
        let previousGroup, shown=0, hidden=0;
        const order=allThreads?threadOrder:preferredThreads;
        if(enabled.has("threads"))for(const id of order){
            if(activeThread>=0 && activeThread!==id)continue;
            const indices=byThread.get(id)||[],states=statesByThread.get(id)||[];
            const stacks=(stacksByThread.get(id)||[]).filter(s=>s[0]>=range[0]&&s[0]<=range[1]);
            if(!indices.length&&!states.length&&!stacks.length)continue;
            // A scope lane has the same depth throughout the selected time window.
            if(activeThread<0 && !allThreads && shown>=shortList && !pins.has("thread"+id) && !pins.has("stack"+id)) {
                if((indices.length && endsByThread.get(id).at(-1)>range[0] && data.events[indices[0]][0]<range[1]) ||
                   stacks.length || states.some(r=>intersects(r,range)))hidden++;
                continue;
            }
            const events=[];
            visitEvents(id,range,r=>events.push(r));
            const visible=states.filter(r=>intersects(r,range));
            if(!events.length&&!visible.length&&!stacks.length)continue;
            const [, , group, processName] = data.threads[id];
            shown++;
            if(group && activeThread<0 && allThreads){
                if(group!==previousGroup){
                    const toggle=document.createElement("button");
                    const expanded=!collapsedGroups.has(group);
                    toggle.setAttribute("aria-expanded",String(expanded));
                    toggle.textContent=(expanded?"▾ ":"▸ ")+(processName||"进程")+" · PID "+group;
                    toggle.onclick=()=>{if(expanded)collapsedGroups.add(group);else collapsedGroups.delete(group);drawTracks();};
                    toggle.className="trackgroup";box.append(toggle);previousGroup=group;
                }
                if(collapsedGroups.has(group)&&!pins.has("thread"+id)&&!pins.has("stack"+id))continue;
            }
            const offset=visible.length?17:0, depth=events.reduce((v,r)=>Math.max(v,r[4]+1),0);
            const expanded=deepThreads.has(id), levels=expanded?depth:Math.min(depth,shortDepth);
            newTrack("thread"+id,threadLabel(id),Math.max(18,offset+levels*15),(ctx,w,x)=>{
                for(const r of visible)block(ctx,x(r[0]),0,x(r[1])-x(r[0]),14,stateColors[r[3]]||"#807580",stateNames[r[3]]||r[3]);
                for(const r of events)if(r[4]<levels)block(ctx,x(r[0]),offset+r[4]*15,x(r[1])-x(r[0]),14,eventColor(r[3]),data.names[r[3]]);
            },(t,y)=>{
                const r=y<offset?visible.find(v=>v[0]<=t&&t<v[1]):events.find(v=>v[4]===Math.floor((y-offset)/15)&&v[0]<=t&&t<v[1]);
                if(!r)return "";return (y<offset?r[3]:data.names[r[3]])+" · "+fmt(r[1]-r[0])+" ms";
            },(t,y)=>{if(y<offset){const state=visible.find(v=>v[0]<=t&&t<v[1]);if(state)setRange(state[0],state[1]);return;}
                const r=events.find(v=>v[4]===Math.floor((y-offset)/15)&&v[0]<=t&&t<v[1]);if(r)showRelations(id,r[3],r);},
            ()=>{activeThread=activeThread===id?-1:id;el("thread").value=String(activeThread);refresh();}, null,
            depth>shortDepth?{title:expanded?"收起层级":"展开 "+depth+" 层",open:expanded,
                toggle:()=>{if(expanded)deepThreads.delete(id);else deepThreads.add(id);drawTracks();}}:null);
            if(stacks.length)newTrack("stack"+id,threadLabel(id)+" · CPU 样本",20,(ctx,w,x)=>{
                for(const s of stacks)block(ctx,x(s[0]),2,1,14,"#795d8e","");
            },t=>{const s=nearest(stacks,t);return s?pointTime(s[0])+" · "+s[2].join(" ← "):"";},
            t=>{const s=nearest(stacks,t);if(s)el("status").value=threadLabel(id)+" · "+pointTime(s[0])+" · "+s[2].join(" ← ");});
        }
        if(enabled.has("metrics"))for(const [name,points] of Object.entries(data.metrics)){
            const inRange=points.filter(r=>r[0]>=range[0]&&r[0]<=range[1]);
            newTrack("metric"+name,name,31,(ctx,w,x)=>{
                if(!inRange.length){ctx.fillStyle="#64787a";ctx.fillText("选区内无采样点",5,18);return;}
                const max=inRange.reduce((v,r)=>Math.max(v,r[1]),1);
                for(const [t,val] of inRange){ctx.beginPath();ctx.fillStyle="#4776a1";ctx.arc(x(t),27-val/max*22,2.5,0,Math.PI*2);ctx.fill();}
            },t=>{const p=nearest(inRange,t);return p?pointTime(p[0])+" · "+name+" "+fmt(p[1]):"";});
        }
        if(!box.childElementCount)box.textContent="选区内没有已启用的轨道数据。";
        el("clearPins").hidden=!pins.size;
        const more=el("moreThreads");more.hidden=activeThread>=0||!enabled.has("threads")||(!hidden&&!allThreads);
        more.textContent=allThreads?"收起其他线程":"展开其他线程";
        el("laneHint").textContent=activeThread>=0?"只显示 "+threadLabel(activeThread):shown?"当前显示 "+shown+" 条线程":"";
        el("thread").parentElement.hidden=!data.threads.length;
    }
    function nearest(rows,t){let best=null,d=Infinity;for(const row of rows){const cost=Math.abs(row[0]-t);if(cost<d){best=row;d=cost;}}return best;}
    let photoIndex=-1;
    const shotTime=shot=>pointTime(shot[0])+(shot[2]?" ± "+fmt(shot[2],1)+" ms":"");
    function showPhoto(index){
        if(index<0||index>=data.shots.length)return;
        photoIndex=index;const shot=data.shots[index],dialog=el("photo");
        dialog.querySelector("img").src=shot[1];el("photoTime").value=shotTime(shot);
        el("photoPrev").disabled=index===0;el("photoNext").disabled=index+1===data.shots.length;
        if(!dialog.open)dialog.showModal();
    }
    el("photoPrev").onclick=()=>showPhoto(photoIndex-1);el("photoNext").onclick=()=>showPhoto(photoIndex+1);
    el("photo").onkeydown=e=>{if(e.key==="ArrowLeft")showPhoto(photoIndex-1);if(e.key==="ArrowRight")showPhoto(photoIndex+1);};
    function drawGallery(){
        const box=el("gallery");box.replaceChildren();if(!data.shots.length)return;
        const t=focusedFrame?(focusedFrame[1]+focusedFrame[0])/2:(range[0]+range[1])/2;
        const before=data.shots.findLast(s=>s[0]<=t),after=data.shots.find(s=>s[0]>=t);
        for(const shot of new Set([before,after]))if(shot){
            const img=document.createElement("img"),figure=document.createElement("figure"),caption=document.createElement("figcaption");
            img.src=shot[1];img.alt="查看 "+shotTime(shot)+" 的画面";img.tabIndex=0;img.setAttribute("role","button");
            caption.textContent=shotTime(shot);img.onclick=()=>showPhoto(data.shots.indexOf(shot));
            img.onkeydown=e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();img.click();}};
            figure.append(img,caption);box.append(figure);
        }
    }
    function accumulate(rows,key,label,thread,value,tid=-1,nid=-1){
        let row=rows.get(key);
        if(!row){row={key,label,thread,count:0,total:0,min:Infinity,max:0,tid,nid};rows.set(key,row);}
        row.count++;row.total+=value;row.min=Math.min(row.min,value);row.max=Math.max(row.max,value);
    }
    function statistics(r, record=data, selfTime=false) {
        const rows=new Map();
        const accept=tid=>activeThread<0||(record===data?tid===activeThread:record.threads[tid][1]===threadLabel(activeThread));
        function addEvent(e, index){
            const duration=overlap(e[0],e[1],r);if(!duration)return;
            accumulate(rows,"e/"+e[2]+"/"+e[3],record.names[e[3]],record.threads[e[2]][1],duration,e[2],e[3]);
            if(selfTime && parentIndex[index]>=0){
                const p=record.events[parentIndex[index]],parent=rows.get("e/"+p[2]+"/"+p[3]);
                if(parent)parent.children=(parent.children||0)+duration;
            }
        }
        if(record===data){for(const tid of byThread.keys())if(accept(tid))visitEvents(tid,r,addEvent);}
        else for(const e of record.events)if(accept(e[2]))addEvent(e);
        for(const f of record.frames)if(f[0]>=r[0]-1e-6&&f[1]<=r[1]+1e-6)
            accumulate(rows,"frames",record.frameLabel,"—",f[1]-f[0]);
        for(const f of record.renderFrames||[])if(f[0]>=r[0]-1e-6&&f[1]<=r[1]+1e-6)
            accumulate(rows,"renderframes","UE 渲染帧","—",f[1]-f[0]);
        for(const s of record.states)if(accept(s[2])){
            const duration=overlap(s[0],s[1],r);
            if(duration)accumulate(rows,"s/"+s[2]+"/"+s[3],s[3],record.threads[s[2]][1],duration,s[2]);
        }
        for(const row of rows.values())row.avg=row.total/row.count;
        return rows;
    }
    let currentStats=null, sampleLimit=200;
    function ensureStats(){if(!currentStats)currentStats=statistics(range,data,true);return currentStats;}
    function cells(tr,values) {for(const val of values){const c=tr.insertCell();c.textContent=String(val);c.title=c.textContent;}return tr;}
    function showRelations(tid,nid,occurrence=null){
        if(nid<0){el("relations").hidden=true;return;}
        if(pane!=="stats")changePane("stats");
        el("relationTitle").textContent=threadLabel(tid)+" · "+data.names[nid];
        const stat=ensureStats().get("e/"+tid+"/"+nid);
        el("eventSummary").textContent=stat?stat.count+" 次调用 · 总计 "+fmt(stat.total)+" ms · 自身累计 "+
            fmt(Math.max(0,stat.total-(stat.children||0)))+" ms · 最长一次 "+fmt(stat.max)+" ms":"";
        el("occurrence").hidden=!occurrence;
        if(occurrence){
            el("eventTime").textContent="本次调用 "+fmtRange(occurrence)+" · "+fmt(duration(occurrence))+" ms";
            el("zoomEvent").onclick=()=>{remember();activeThread=tid;el("thread").value=String(tid);
                deepThreads.add(tid);setRange(occurrence[0],occurrence[1],false);changePane("timeline");};
        }
        const callers=new Map(),callees=new Map();
        visitEvents(tid,range,(r,i)=>{
            const p=data.events[parentIndex[i]],dur=overlap(r[0],r[1],range);
            if(!dur||!p)return;
            if(r[3]===nid)callers.set(p[3],(callers.get(p[3])||0)+dur);
            if(p[3]===nid)callees.set(r[3],(callees.get(r[3])||0)+dur);
        });
        for(const [node,items] of [[el("callers"),callers],[el("callees"),callees]]){
            node.replaceChildren();
            for(const [key,total] of [...items].sort((a,b)=>b[1]-a[1])){
                const entry=document.createElement("button");entry.textContent=data.names[key]+" · "+fmt(total)+" ms";
                entry.onclick=()=>showRelations(tid,key);node.append(entry);
            }if(!items.size)node.textContent="该选区没有记录";
        }el("relations").hidden=false;
    }
    function tableValues(r){return [r.label,r.thread,r.count,fmt(r.total),fmt(r.avg),fmt(r.min),fmt(r.max)];}
    function drawStats(){
        const q=el("search").value.toLocaleLowerCase();
        sortedRows=[...ensureStats().values()].filter(r=>(r.label+" "+r.thread).toLocaleLowerCase().includes(q));
        sortedRows.sort((a,b)=>(typeof a[sort]==="number"?a[sort]-b[sort]:a[sort].localeCompare(b[sort]))*(descending?-1:1));
        const body=el("stats").tBodies[0];body.replaceChildren();
        for(const r of sortedRows.slice(0,limit)){
            const tr=cells(body.insertRow(),tableValues(r));tr.cells[0].className="name";
            tr.dataset.key=r.key;tr.setAttribute("aria-selected",String(selectedKeys.has(r.key)));
            tr.onclick=e=>{
                const ai=sortedRows.findIndex(v=>v.key===anchorKey),bi=sortedRows.indexOf(r);
                if(e.shiftKey&&ai>=0){
                    if(!e.ctrlKey&&!e.metaKey)selectedKeys.clear();
                    for(const row of sortedRows.slice(Math.min(ai,bi),Math.max(ai,bi)+1))selectedKeys.add(row.key);
                }else if(e.ctrlKey||e.metaKey){if(selectedKeys.has(r.key))selectedKeys.delete(r.key);else selectedKeys.add(r.key);anchorKey=r.key;}
                else{selectedKeys=new Set([r.key]);anchorKey=r.key;}
                for(const line of body.rows)line.setAttribute("aria-selected",String(selectedKeys.has(line.dataset.key)));
                showRelations(r.tid,r.nid);el("copy").disabled=!selectedKeys.size;
            };
        }
        el("copy").disabled=!selectedKeys.size;el("more").hidden=sortedRows.length<=limit;
        el("statHint").textContent=sortedRows.length?sortedRows.length+" 项 · 事件耗时按选区截取，帧统计只计完整帧。":q?"没有匹配项。":"选区内无完整帧或计时事件。";
        const sampleBody=el("samples");sampleBody.replaceChildren();let count=0;
        for(const name of metricNames)if(name.toLocaleLowerCase().includes(q)){
            for(const [t,value] of data.metrics[name])if(t>=range[0]&&t<=range[1]){
                if(count<sampleLimit)cells(sampleBody.insertRow(),[name,pointTime(t),fmt(value)]);
                count++;
            }
        }
        el("samplesPanel").hidden=!metricNames.length;el("sampleCount").textContent=count?count+" 个选区内采样点":"此选区内没有匹配的资源采样点。";
        el("moreSamples").hidden=count<=sampleLimit;
    }
    async function copyRows(){
        const rows=sortedRows.filter(r=>selectedKeys.has(r.key));if(!rows.length)return;
        const tsv=[["事件","线程","次数","总计 ms","平均 ms","最小 ms","最大 ms"],...rows.map(tableValues)]
            .map(r=>r.map(v=>String(v).replace(/[\t\r\n]/g," ")).join("\t")).join("\n");
        try{await navigator.clipboard.writeText(tsv);}
        catch{const t=document.createElement("textarea");t.value=tsv;document.body.append(t);t.select();document.execCommand("copy");t.remove();}
        el("status").value="已复制 "+rows.length+" 项。";
    }
    function difference(){
        el("pair").textContent="左："+(left?fmtRange(left):"未设定")+"　 右："+(right?fmtRange(right,referenceIndex?.origin??timeOrigin):"未设定")
            +(reference?"（"+reference.title+"，按线程名和事件名对齐）":"");
        el("comparison").hidden=!left||!right;
        if(!left||!right)return;
        function comparisonStats(r,record) {
            const raw=statistics(r,record);if(!reference)return raw;
            const matched=new Map();
            for(const row of raw.values()) {
                const key=JSON.stringify([row.key.split("/")[0],row.thread,row.label]);
                if(matched.has(key))matched.get(key).total+=row.total;else matched.set(key,{...row});
            }
            return matched;
        }
        const a=comparisonStats(left,data),b=comparisonStats(right,reference||data),rows=[];
        for(const key of new Set([...a.keys(),...b.keys()])){
            const x=a.get(key),y=b.get(key),r=x||y;
            const usage=r.key.startsWith("s/")&&r.label==="Running";
            const l=(x?.total||0)*(usage?100/(left[1]-left[0]):1),v=(y?.total||0)*(usage?100/(right[1]-right[0]):1);
            rows.push([usage?"线程使用率":r.label,r.thread,l,v,l-v,usage?"%":" ms"]);
        }
        rows.sort((x,y)=>Math.abs(y[4])-Math.abs(x[4]));
        const body=el("diff");body.replaceChildren();
        for(const [name,thread,l,r,d,unit] of rows.slice(0,500)){
            const row=cells(body.insertRow(),[name,thread,fmt(l)+unit,fmt(r)+unit,fmt(d)+(unit==="%"?" 个百分点":unit)]);
            row.lastChild.className=d>0?"hot":d<0?"cold":"";
        }
        const graph=el("compareGraph");
        if(!data.events.length && !reference?.events.length){graph.hidden=true;el("compareHint").textContent="记录没有引擎作用域，无法生成对比火焰图。";return;}
        graph.hidden=false;
        const roots=new Map();
        function child(children,id,label){
            if(!children.has(id))children.set(id,{label,left:0,right:0,children:new Map()});
            return children.get(id);
        }
        function aggregateTree(record,groups,parents,interval,side) {
          const nodes=new Map();
          for(const [tid,indices] of groups){
            const label=record.threads[tid][1];
            if(activeThread>=0 && (record===data ? activeThread!==tid : label!==threadLabel(activeThread)))continue;
            const root=child(roots,reference?label:tid,label);
            for(const i of indices){
                const e=record.events[i],duration=overlap(e[0],e[1],interval);
                if(!duration)continue;
                const parent=nodes.get(parents[i])||root;
                const name=record.names[e[3]],node=child(parent.children,name,name);
                node[side]+=duration;nodes.set(i,node);if(parent===root)root[side]+=duration;
            }
          }
        }
        aggregateTree(data,byThread,parentIndex,left,"left");
        aggregateTree(reference||data,referenceIndex?.groups||byThread,referenceIndex?.parents||parentIndex,right,"right");
        let maxDepth=0;
        function measure(items,depth){for(const n of items.values()){maxDepth=Math.max(depth,maxDepth);measure(n.children,depth+1);}}
        measure(roots,0);
        const [ctx,w]=canvasContext(graph,Math.max(22,(1+maxDepth)*18));
        const boxes=[];
        function paint(items,x,y,width,denominator){
            for(const n of items.values()){
                const weight=n.left+n.right,nw=weight/denominator*width;if(!Number.isFinite(nw))continue;
                const diff=n.left-n.right;
                if(nw>.4){block(ctx,x,y,nw-.3,16,Math.abs(diff)<.00001?"#b4bfc6":diff>0?"#cd6661":"#4b9774",n.label);
                    boxes.push([x,y,nw,n]);if(n.children.size)paint(n.children,x,y+18,nw,weight);}
                x+=nw;
            }
        }
        const total=[...roots.values()].reduce((sum,n)=>sum+n.left+n.right,0);
        if(total)paint(roots,0,0,w,total);
        graph.onmousemove=e=>{const b=boxes.find(([x,y,width])=>e.offsetX>=x&&e.offsetX<x+width&&e.offsetY>=y&&e.offsetY<y+16);
            graph.title=b?b[3].label+" · 左 "+fmt(b[3].left)+" / 右 "+fmt(b[3].right)+" ms":"";};
        el("compareHint").textContent="宽度按两段合计耗时分配；颜色表示左减右。差异表按绝对差值显示前 500 项。";
    }
    function saveRange(){
        const filtered={...data,timeOrigin,window:range.slice(),frames:data.frames.filter(f=>f[0]>=range[0]-1e-6&&f[1]<=range[1]+1e-6),
            notes:[...data.notes],events:[],states:[],frequencies:[],metrics:{},shots:data.shots.filter(s=>s[0]>=range[0]&&s[0]<=range[1]),
            threads:[],names:[],stacks:[],renderFrames:data.renderFrames.filter(f=>f[0]>=range[0]-1e-6&&f[1]<=range[1]+1e-6)};
        delete filtered.view;
        delete filtered.reference;
        filtered.scenes=scenes.filter(s=>s[1]>=range[0]&&s[2]<=range[1]);
        const tids=new Map(),names=new Map();
        function remap(map,out,original,key){if(!map.has(key)){map.set(key,out.length);out.push(original[key]);}return map.get(key);}
        for(const e of data.events)if(intersects(e,range))filtered.events.push([Math.max(e[0],range[0]),Math.min(e[1],range[1]),
            remap(tids,filtered.threads,data.threads,e[2]),remap(names,filtered.names,data.names,e[3]),e[4]]);
        for(const s of data.states)if(intersects(s,range))filtered.states.push([Math.max(s[0],range[0]),Math.min(s[1],range[1]),
            remap(tids,filtered.threads,data.threads,s[2]),s[3],s[4]]);
        for(const s of data.stacks)if(s[0]>=range[0]&&s[0]<=range[1])filtered.stacks.push([s[0],remap(tids,filtered.threads,data.threads,s[1]),s[2]]);
        for(const points of freqByCore.values()){
            const prev=points.findLast(p=>p[0]<range[0]);if(prev)filtered.frequencies.push([range[0],prev[1],prev[2]]);
            for(const point of points)if(point[0]>=range[0]&&point[0]<=range[1])filtered.frequencies.push(point);
        }
        for(const [key,points] of Object.entries(data.metrics))filtered.metrics[key]=points.filter(p=>p[0]>=range[0]&&p[0]<=range[1]);
        downloadReport(filtered,"PerfZY-"+fmt(range[0])+"-"+fmt(range[1])+"ms.html");
    }
    function downloadReport(payload, filename){
        const html=layout.cloneNode(true);html.querySelector("#record").textContent=JSON.stringify(payload).replace(/</g,"\\u003c");
        const url=URL.createObjectURL(new Blob(["<!doctype html>\n",html.outerHTML],{type:"text/html;charset=utf-8"}));
        const link=document.createElement("a");link.href=url;link.download=filename;link.click();
        setTimeout(()=>URL.revokeObjectURL(url),1500);
    }
    function drawFocus() {
        el("focusTitle").textContent=focusedFrame?focusedLabel+" #"+focusedFrame[2]+"　"+fmt(duration(focusedFrame))+" ms":
            activeThread>=0?threadLabel(activeThread)+" · 选中区间":pickedItem?.label||"当前区间";
        const longestRun=kind==="runs"&&pickedItem?.thread===activeThread&&pickedItem.row[0]===range[0]&&pickedItem.row[1]===range[1];
        el("frameDetail").textContent=fmtRange(range)+" · "+(longestRun?"最长连续运行 ":"")+fmt(duration(range))+" ms";
        el("maxFrame").hidden=el("rangePeak").hidden=!hasFrames;
        el("prevFrame").textContent=hasFrames?"上一帧":"上一段";el("nextFrame").textContent=hasFrames?"下一帧":"下一段";
        el("prevFrame").disabled=hasFrames?!adjacent(-1):range[0]<=full[0];
        el("nextFrame").disabled=hasFrames?!adjacent(1):range[1]>=full[1];
        el("backRange").disabled=!history.length;
        el("zoomOut").disabled=el("reset").disabled=range[0]===full[0]&&range[1]===full[1]&&activeThread<0;
        el("zoomIn").disabled=duration(range)<=.001;
        const samples=el("nearby");samples.hidden=!metricNames.length;samples.textContent="";
        if(metricNames.length){
            const t=(range[0]+range[1])/2, points=[];
            for(const name of metricNames){const p=nearest(data.metrics[name],t);
                if(p)points.push(name+" "+fmt(p[1])+"（"+pointTime(p[0])+"，距选区中心 "+fmt(Math.abs(p[0]-t),1)+" ms）");}
            samples.textContent="最近资源采样　"+points.join("　");
        }
    }
    function drawHotspots() {
        const box=el("hotspots");box.replaceChildren();box.hidden=true;
        if(!focusedFrame || !data.events.length)return;
        const rows=[...ensureStats().values()].filter(r=>r.nid>=0);
        const own=r=>Math.max(0,r.total-(r.children||0));
        rows.sort((a,b)=>own(b)-own(a));
        if(!rows.length)return;
        box.hidden=false;const label=document.createElement("small");label.textContent="帧内自身耗时";box.append(label);
        for(const row of rows.slice(0,3)){
            const button=document.createElement("button");button.className="chip";
            button.textContent=row.label+" · "+fmt(own(row))+" ms";
            button.title=row.thread+" · 已扣除记录到的直接子事件，含等待时间。点击查看调用关系。";
            button.onclick=()=>showRelations(row.tid,row.nid);box.append(button);
        }
    }
    function drawPane(){
        if(pane==="timeline"){drawTracks();drawGallery();}
        if(pane==="stats")drawStats();
        if(pane==="compare")difference();
    }
    function changePane(next) {
        if(!["timeline","stats","compare"].includes(next))return;
        pane=next;
        for(const [key,id] of [["timeline","timelinePanel"],["stats","statPanel"],["compare","comparePanel"]])el(id).hidden=key!==pane;
        for(const button of document.querySelectorAll("[data-pane]"))button.setAttribute("aria-pressed",String(button.dataset.pane===pane));
        drawPane();
    }
    for(const button of document.querySelectorAll("[data-pane]"))button.onclick=()=>changePane(button.dataset.pane);
    if(!data.events.length)document.querySelector('[data-pane="stats"]').textContent="选区数据";
    el("closeRelations").onclick=()=>{el("relations").hidden=true;};
    el("moreSamples").onclick=()=>{sampleLimit+=500;drawStats();};
    function refresh(){
        currentStats=null;sampleLimit=200;
        drawOverview();drawRank();drawFocus();drawHotspots();drawPane();
        el("maxFrame").disabled=!allMax;el("maxEvent").disabled=focusEvent<0;
    }
    function maxEvent(){
        if(data.frames.length){
            const values=frameSeries(focusEvent).values;
            let best=-1,peak=0;
            data.frames.forEach((f,i)=>{if(f[0]>=range[0]-1e-6&&f[1]<=range[1]+1e-6&&values[i]>peak){best=i;peak=values[i];}});
            if(best>=0){chooseFrame(data.frames[best],true);return;}
        }
        const row=largest(data.events,range,r=>r[3]===focusEvent&&(activeThread<0||r[2]===activeThread));
        if(!row){el("status").value="选区内没有完整的该事件。";return;}
        focusedFrame=frameUnder((row[0]+row[1])/2);setRange(row[0],row[1]);showRelations(row[2],row[3]);
    }
    el("save").onclick=saveRange;el("copy").onclick=copyRows;el("more").onclick=()=>{limit+=500;drawStats();};
    el("saveView").onclick=()=>downloadReport({...data,scenes,reference,view:{range,left,right,activeThread,
        watch:[...watch],focusEvent,frame:focusedFrame,frameLabel:focusedLabel,pins:[...pins],enabled:[...enabled],
        search:el("search").value,sort,descending,pane,allThreads,deepThreads:[...deepThreads],rankOrder:el("rankOrder").value,listPage}},"PerfZY-完整报告.html");
    function drawScenes(){
        const list=el("sceneList");list.replaceChildren();
        for(const [index,scene] of scenes.entries()){
            const row=document.createElement("div");row.className="toolbar";
            const name=document.createElement("button");name.textContent=scene[0]+" · "+fmtRange(scene.slice(1));
            name.onclick=()=>{setRange(scene[1],scene[2]);changePane("stats");};
            const save=document.createElement("button");save.textContent="保存场景报告";
            save.onclick=()=>{focusedFrame=null;setRange(scene[1],scene[2]);saveRange();};
            const remove=document.createElement("button");remove.textContent="移除标记";
            remove.onclick=()=>{scenes.splice(index,1);drawScenes();};row.append(name,save,remove);list.append(row);
        }
    }
    el("addScene").onclick=()=>{const name=el("sceneName").value.trim();if(!name){el("sceneName").focus();return;}
        scenes.push([name,...range]);el("sceneName").value="";drawScenes();};
    drawScenes();
    el("thread").onchange=()=>{activeThread=Number(el("thread").value);selectedKeys.clear();el("relations").hidden=true;refresh();};
    el("overviewEvent").oninput=()=>{matchingNames();focusEvent=data.names.indexOf(el("overviewEvent").value);
        if(focusEvent>=0)watch.add(focusEvent);drawWatch();drawOverview();el("maxEvent").disabled=focusEvent<0;};
    el("search").oninput=()=>{limit=200;drawStats();};
    el("maxFrame").onclick=()=>chooseFrame(allMax,true,mainLabel);
    el("rangePeak").onclick=()=>{const peak=largest(mainFrames,range,()=>true);
        if(peak)chooseFrame(peak,true,mainLabel);else el("status").value="选区内没有完整帧。";};
    el("maxEvent").onclick=maxEvent;el("reset").onclick=()=>{remember();focusedFrame=null;pickedItem=null;activeThread=-1;el("thread").value="-1";setRange(...full,false);};
    function useReference(other) {
        if(other.version!==1 || !["frames","events","threads","names","states","frequencies"].every(k=>Array.isArray(other[k])))
            throw new Error("请选择由 PerfZY 生成的深度分析 HTML。");
        const groups=new Map(),parents=new Int32Array(other.events.length).fill(-1);
        other.events.forEach((e,i)=>append(groups,e[2],i));indexParents(other,groups,parents);
        const chosen=other.view?.range||other.window;
        let start=Infinity,end=-Infinity;
        for(const rows of [other.frames,other.renderFrames||[],other.events,other.states]){
            for(const e of rows){start=Math.min(start,e[0]);end=Math.max(end,e[1]);}
        }
        for(const points of [...Object.values(other.metrics||{}),other.frequencies||[],other.stacks||[]])
            for(const p of points){start=Math.min(start,p[0]);end=Math.max(end,p[0]);}
        const interval=chosen||[start,Math.max(start+.001,end)];
        if(!interval.every(Number.isFinite)||interval[0]>=interval[1])throw new Error("右侧报告没有可比较的区间。");
        reference={...other};delete reference.reference;referenceIndex={groups,parents,origin:other.timeOrigin??other.window?.[0]??start};
        right=interval.slice();if(!left)left=range.slice();
    }
    let referenceRequest=0;
    el("loadRight").onclick=()=>el("rightFile").click();
    el("rightFile").onchange=async event=>{
        const input=event.target,file=input.files[0];if(!file)return;
        const request=++referenceRequest;
        try{
            const record=await readReport(file);
            if(listeners.signal.aborted||request!==referenceRequest)return;
            useReference(record);difference();
            el("status").value="已在本机载入右侧报告。";
        }catch(error){el("status").value=String(error.message||error);}
        input.value="";
    };
    el("setLeft").onclick=()=>{left=range.slice();difference();};
    el("setRight").onclick=()=>{reference=null;referenceIndex=null;right=range.slice();difference();};
    el("clearPins").onclick=()=>{pins.clear();drawTracks();};el("closePhoto").onclick=()=>el("photo").close();
    for(const button of document.querySelectorAll("[data-sort]"))button.onclick=()=>{
        if(sort===button.dataset.sort)descending=!descending;else{sort=button.dataset.sort;descending=!["thread","label"].includes(sort);}drawStats();
    };
    for(const area of [overview,el("tracks")])area.oncontextmenu=e=>{
        e.preventDefault();const menu=el("menu");menu.hidden=false;
        menu.style.left=Math.min(e.clientX,innerWidth-menu.offsetWidth)+"px";menu.style.top=Math.min(e.clientY,innerHeight-menu.offsetHeight)+"px";
    };
    el("menu").onclick=e=>{const action=e.target.dataset.action;if(action==="detail")changePane("stats");
        else if(action){if(action==="setLeft"||action==="setRight")changePane("compare");el(action).click();}};
    document.addEventListener("click",()=>{el("menu").hidden=true;},opts);
    document.addEventListener("keydown",e=>{
        if(el("photo").open||["INPUT","SELECT","TEXTAREA"].includes(e.target.tagName))return;
        if(e.key==="Escape"){el("menu").hidden=true;return;}
        if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==="c"&&selectedKeys.size&&!String(getSelection())){e.preventDefault();copyRows();return;}
        if(e.ctrlKey||e.metaKey||e.altKey)return;
        if(e.key.toLowerCase()==="m")chooseFrame(focusedFrame,true,focusedLabel);
        if(e.key==="ArrowLeft"||e.key==="ArrowRight"){e.preventDefault();stepFrame(e.key==="ArrowLeft"?-1:1);}
    },opts);
    addEventListener("resize",()=>{cancelAnimationFrame(resize);resize=requestAnimationFrame(()=>{
        drawOverview();if(pane==="timeline")drawTracks();if(pane==="compare")difference();
    });},opts);
    if(data.view){
        const saved=data.view,valid=r=>Array.isArray(r)&&r.length===2&&r.every(Number.isFinite)&&r[0]>=full[0]-.001&&r[1]<=full[1]+.001&&r[0]<r[1];
        const fit=r=>[Math.max(full[0],r[0]),Math.min(full[1],r[1])];
        if(valid(saved.range))range=fit(saved.range);if(valid(saved.left))left=fit(saved.left);if(valid(saved.right))right=fit(saved.right);
        if(Number.isInteger(saved.activeThread)&&saved.activeThread>=0&&saved.activeThread<data.threads.length)activeThread=saved.activeThread;
        el("thread").value=String(activeThread);
        for(const id of saved.watch||[])if(Number.isInteger(id)&&id>=0&&id<data.names.length)watch.add(id);
        focusEvent=watch.has(saved.focusEvent)?saved.focusEvent:-1;el("overviewEvent").value=data.names[focusEvent]||"";drawWatch();
        if(Array.isArray(saved.frame)){
            const isRender=saved.frameLabel==="UE 渲染帧";
            const track=isRender?data.renderFrames:data.frames;
            focusedFrame=track.find(f=>f[2]===saved.frame[2]&&f[0]===saved.frame[0]&&f[1]===saved.frame[1])||null;
            focusedLabel=isRender?"UE 渲染帧":data.frameLabel;
        }
        for(const key of saved.pins||[]) if(typeof key==="string")pins.add(key);
        if(Array.isArray(saved.enabled))for(const input of el("trackChoices").querySelectorAll("input")){
            input.checked=saved.enabled.includes(input.dataset.track);if(!input.checked)enabled.delete(input.dataset.track);
        }
        if(typeof saved.search==="string")el("search").value=saved.search;
        if(["label","thread","count","total","avg","min","max"].includes(saved.sort))sort=saved.sort;
        if(typeof saved.descending==="boolean")descending=saved.descending;
        if(!hasFrames && activeThread>=0)pickedItem=items.find(item=>item.thread===activeThread)||null;
        allThreads=saved.allThreads===true;
        for(const id of saved.deepThreads||[])if(Number.isInteger(id))deepThreads.add(id);
        if(hasFrames && saved.rankOrder==="time")el("rankOrder").value="time";
        if(Number.isInteger(saved.listPage))listPage=saved.listPage;
        if(["stats","compare"].includes(saved.pane))pane=saved.pane;
    }else if(!data.window){
        if(allMax){focusedFrame=allMax;focusedLabel=mainLabel;range=allMax.slice(0,2);}
        else if(items.length && (kind==="runs"||kind==="events")){
            pickedItem=items[0];activeThread=pickedItem.thread;el("thread").value=String(activeThread);
            range=pickedItem.row.slice(0,2);
        }
    }
    if(data.reference)useReference(data.reference);
    drawOverview();drawRank();drawFocus();drawHotspots();changePane(pane);el("maxEvent").disabled=focusEvent<0;
    }
    openViewer(initial);
    initial=null;
})();

