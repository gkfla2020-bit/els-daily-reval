import urllib.request, urllib.parse, json
UA={"User-Agent":"Mozilla/5.0"}
def t(name,u,data=None,h={}):
    try:
        r=urllib.request.urlopen(urllib.request.Request(u,data=data,headers={**UA,**h}),timeout=25); b=r.read()
        print("OK ",r.status,name,len(b),b[:120])
    except Exception as e: print("ERR",name,e)
t("index.krx main","https://index.krx.co.kr/")
t("index.krx otp","https://index.krx.co.kr/contents/COM/GenerateOTP.jspx?bld=%2FIDX%2F03%2F0304%2F03040101%2Fmkd03040101T2_02&name=form",h={"Referer":"https://index.krx.co.kr/contents/MKD/03/0304/03040101/MKD03040101T2.jsp"})
t("open.krx main","https://open.krx.co.kr/")
t("data.krx main","https://data.krx.co.kr/")
t("data.krx json","https://data.krx.co.kr/comm/bldAttendant/getJsonData.cmd",data=urllib.parse.urlencode({"bld":"dbms/MDC/STAT/standard/MDCSTAT00301","indIdx":"1","indIdx2":"028","strtDd":"20261125","endDd":"20261201"}).encode(),h={"Referer":"https://data.krx.co.kr/contents/MDC/MDI/mdiLoader/index.cmd"})
t("global.krx","https://global.krx.co.kr/")
t("naver K200","https://fchart.stock.naver.com/sise.nhn?symbol=KPI200&timeframe=day&count=2&requestType=0")
t("ecos","https://ecos.bok.or.kr/api/StatisticSearch/sample/json/kr/1/1/817Y002/D/20261125/20261201/010200000")
