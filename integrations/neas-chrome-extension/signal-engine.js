// NEAS read-only signal engine. Closed candles only; EMA 9/21 and Wilder RSI 7.
export function ema(values, period) {
 if (!Array.isArray(values) || values.length < period || !values.every(Number.isFinite)) return null;
 const k=2/(period+1); let v=values.slice(0,period).reduce((a,b)=>a+b,0)/period;
 for (const p of values.slice(period)) v=p*k+v*(1-k); return v;
}
export function rsi(values, period=7) {
 if (!Array.isArray(values)||values.length<=period||!values.every(Number.isFinite)) return null;
 let g=0,l=0; for(let i=1;i<=period;i++){const d=values[i]-values[i-1];if(d>0)g+=d;else l-=d;}
 let ag=g/period,al=l/period; for(let i=period+1;i<values.length;i++){const d=values[i]-values[i-1];ag=(ag*(period-1)+Math.max(d,0))/period;al=(al*(period-1)+Math.max(-d,0))/period;}
 if(ag===0&&al===0)return 50;if(al===0)return 100;return 100-100/(1+ag/al);
}
export function calculateSignal(candles) {
 const c=candles.filter(x=>x&&x.closed&&Number.isFinite(x.close));const p=c.map(x=>x.close);
 if(p.length<30)return {signal:'WAIT',reason:'Need at least 30 closed candles.'};
 const e9=ema(p,9),e21=ema(p,21),r=rsi(p,7),pe9=ema(p.slice(0,-1),9),pe21=ema(p.slice(0,-1),21),last=c[c.length-1];
 const up=e9>pe9&&e21>pe21,down=e9<pe9&&e21<pe21,bull=last.close>last.open,bear=last.close<last.open;
 const buy=e9>e21&&up&&r>50&&r<=70&&bull,sell=e9<e21&&down&&r>=30&&r<50&&bear;
 return {signal:buy?'BUY':sell?'SELL':'WAIT',reason:buy?'EMA alignment/rising, RSI 50–70, bullish closed candle.':sell?'EMA alignment/falling, RSI 30–50, bearish closed candle.':'Checklist not fully aligned.',values:{ema9:e9,ema21:e21,rsi7:r,close:last.close},candleTime:last.openTime};
}