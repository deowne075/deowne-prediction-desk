import json,os,sys,datetime
sys.path.insert(0,os.path.expanduser('~/predicted-desk'))
import bot
KEY=os.environ['CT_API_KEY']; BASE='https://api.predicted.gg'
CAND=[('ISRAEL_X_IRAN_CEASEFIRE',1000),('MADURO_BE_THE_LEADER',1000),('SPIDER_MAN_BRAND_NEW_DAY',1000),('FED_INCREASE_INTEREST_RATES_AFTER_THE_JANUARY',750),('B300_AVERAGE_RENTAL',750),('H200_AVERAGE_RENTAL',500),('BITCOIN_DIP_TO_40000',500),('BITCOIN_DIP_TO_42PT5K',500),('BITCOIN_REACH_52PT5K',500),('BITCOIN_REACH_55K',500),('GOOGLE_HAVE_THE_BEST_AI_MODEL',500),('SHEIKH_HASINA_RETURN',500)]
ins=bot.list_open_instruments(BASE,KEY)
sel=[]
for sub,notional in CAND:
    m=[i['symbol'] for i in ins if sub in i['symbol'] and i['symbol'].endswith('_YES.POLYMARKET')]
    if m: sel.append((m[0],notional))
    else: print('NOMATCH',sub)
print('selected',len(sel))
tokmap=bot.find_contracts([s for s,_ in sel])
books=bot.fetch_books(list(tokmap.values()))
statep=os.path.expanduser('~/predicted-desk/.tag_state.json')
try: n=json.load(open(statep)).get('last_n',10)
except Exception: n=10
fh=open(os.path.expanduser('~/predicted-desk/trades.log'),'a')
for sym,notional in sel:
    t=tokmap.get(sym); b=books.get(t) if t else None
    if not b: print('SKIP nobook',sym); continue
    bid,ask=b
    if not (0.01<=ask<=0.999): print('SKIP ask',sym,ask); continue
    n+=1; coid=f'mf1.8f09b3f9.{n}'; qty=round(notional/ask,2)
    payload={'client_order_id':coid,'symbol':sym,'asset_class':'prediction','side':'buy','type':'limit','qty':f'{qty:.2f}','limit_price':f'{ask:.3f}','time_in_force':'gtc'}
    status='refused'; oid=''
    try:
        acc=bot.api_json(BASE,KEY,'/v1/orders',payload)
        rec=acc.get('receipt') if isinstance(acc.get('receipt'),dict) else {}
        od=acc.get('order') if isinstance(acc.get('order'),dict) else {}
        status=str(rec.get('status') or od.get('status') or 'accepted'); oid=str(rec.get('order_id') or od.get('id') or '')
    except Exception as e:
        print('REFUSED',coid,sym,str(e)[:150])
    ts=datetime.datetime.now(datetime.timezone.utc).isoformat()
    fh.write(f'ts={ts} market={sym} side=buy price={ask:.3f} notional={notional:.2f} order_id={oid} client_order_id={coid} fill={status}\n'); fh.flush()
    print(coid,sym,'ask',ask,'qty',qty,'status',status,'oid',oid)
    json.dump({'last_n':n},open(statep,'w'))
fh.close(); print('done last_n',n)
