"""Local recognition of passenger shuttles and shared bicycles."""
import re
import unicodedata

TRAVEL = {
    'shuttle': '往返接送',
    'shuttle_pair': '往返接送·两组同速',
    'shuttle_many': '往返接送·多组同速',
    'shuttle_mixed': '往返接送·两组异速',
    'handoff': '弃车步行',
    'handoff_pair': '弃车步行·两人同速',
    'handoff_mixed': '弃车步行·两人异速',
    'handoff_many': '弃车步行·多人轮用',
}


def groups(s, bike):
    if not bike:
        count = re.search(r'(\d{1,5})(?:名|个|位)?(?:同学|学生|人|队员)', s)
        seats = re.search(r'(?:最多|一次|每次|只能|限坐|限乘|限载|可带)[^。，；]{0,10}?(\d{1,5})(?:名|个|位)?(?:同学|学生|人|队员)', s)
        if count and seats and count.start()<seats.start() and int(seats[1]):
            return (int(count[1])+int(seats[1])-1)//int(seats[1])
    if re.search(r'[一二三四五六1-6]年级.{1,16}[一二三四五六1-6]年级',s):
        return 2
    if not bike and re.search('(?:含司机|包括司机|其中一人驾驶|一人驾驶)',s):
        return None
    match = re.search(r'([两二三四五六七八九十]|[2-9]\d?)(?:个)?(?:人|组|班|队|个年级)(?![车轮])',s)
    if match:
        n=match[1]
        return int(n) if n.isdigit() else '零一两三四五六七八九十'.index(n.replace('二','两'))
    if re.search(r'甲[、,和与]?乙[、,和与]?丙',s):
        return 3
    if re.search(r'甲.{0,15}乙|两名|两位|两个年级|[一二三四五六]年级.{1,12}[一二三四五六]年级',s):
        return 2
    return None


def detect_travel(text):
    if not re.search('车|骑|接送|搭载',text):
        return []
    s=re.sub(r'\s+','',unicodedata.normalize('NFKC',text))[:12000]
    def has(pattern):
        return bool(re.search(pattern,s))
    walk=has('步行|步速|走路|徒步|人速|走一段|行走|走的速度')
    bike=has('自行车|单车|骑车|轮流骑|弃车|骑行')
    left=has(r'弃车|轮流.{0,4}骑|共用.{0,5}(?:自行车|单车)|放车|放下|放在|留下|留在|停放|停在|取车|拿到.{0,3}车|接着骑|换骑|交车|后者骑')
    back=has(r'往返接送|来回接送|(?:返回|折返|回头|回去|调头|掉头|再回|回来).{0,8}接')
    limited=has(r'(?:一次|每次|只能|最多|限载|限坐|限乘|只可|后座可|恰好|刚好).{0,8}(?:载|坐|乘|搭|带|送|装)|(?:分批|轮流)接送')
    if bike and left and (walk or has('弃车步行|轮流骑|共用一辆自行车|步速')) and not back:
        family='handoff'
    elif back and (walk or has('往返接送|来回接送|接送|送到|最短|至少|同时到达')) or (
            limited and (walk or has('接送|往返|同速|步速|骑车送|送.{0,10}上学')) and
            has('同学|学生|载人|乘客|年级|班|甲.{0,12}乙|人|小朋友|接送|送') and
            not has('运货|货物|箱子|货车')):
        family='shuttle'
    else:
        return []
    n=groups(s,family=='handoff')
    if n==1:
        return []
    # Only offer a standard method if the scheduling assumptions are plausible.
    if has(r'不同起点|每人.{0,4}骑两段|分两次骑|轮流多次|变速|提速|加速|减速|速度改变|速度变化|空车速度|返程速度|返回时.{0,5}速度|休息|耽搁|等待|等车|停留|停靠|停了|故障|维修|换乘|错开|晚出发|先出发|出发时间不同|提前出发|相向|相反方向|不同地点|不同时|[两二三四五六多2-9]辆|多次上下|固定.{0,4}站|必须.{0,6}下车|上坡|下坡|逆风|顺风|不能步行|不许步行|不得步行|禁止步行'):
        return [family]
    if not has('最短|最少|至少|最快|尽快|同时到达|同时抵达|同时到终点|同时到校|同时到达终点|最优|最迟'):
        return [family]
    different=has(r'(?:速度|步速|骑速|快慢|步行|骑车).{0,6}(?:不同|不相同|不一样|不等)|比.{1,10}[快慢]')
    # Compare only explicitly identified walking speeds, never a rider vs a walker.
    speeds=re.findall(r'(?:步行|步速|徒步|步行速度|走路)(?:的?速度)?(?:分别|均|都)?(?:为|是)?(?:每小时|每分钟|每秒)?(\d+(?:\.\d+)?)',s)
    pair=re.search(r'(?:步行|步速|骑速|骑车).{0,4}分别.{0,8}?(\d+(?:\.\d+)?)(?:千米|公里|米)?[、和与,](?:每小时)?(\d+(?:\.\d+)?)',s)
    if len(set(speeds))>1 or (pair and pair[1]!=pair[2]):
        different=True
    if has('步行和骑车|步速和骑速|步行与骑车|车速和步速|步速和车速|步行速度和骑车速度') and not len(set(speeds))>1:
        return [family]
    if different:
        return [family,family+'_mixed'] if n==2 else [family]
    equal=has(r'(?:步行|步速|走路|人速|行走)[^骑，。、]{0,10}(?:相同|同速|一样|均为|均是|都为|都是|相等|均以|都以|都每小时)|同速步行') or len(speeds)>1
    if family=='handoff':
        if not has('同时到达|同时抵达|同时到终点|同时到校|最短|最少|最快'):
            return [family]
        if equal and n and n>=2 and has(r'(?:骑车|骑行|骑速|骑自行车).{0,9}(?:相同|同速|一样|均为|都为|相等|都是)'):
            return [family,'handoff_pair' if n==2 else 'handoff_many']
    elif n and (equal or (walk and len(speeds)==1 and not has('分别|其中一组'))):
        return [family,'shuttle_pair' if n==2 else 'shuttle_many']
    return [family]
