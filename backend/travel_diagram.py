"""Draw comparable distance bars using the existing inert SVG vocabulary."""
import math
import xml.etree.ElementTree as ET
from analysis_diagrams import _element, _text, INK, SVG_NS, sanitize_svg, label


def drawing(data, family):
    rows=data['rows']
    unit=data['unit']
    if family not in ('shuttle','handoff') or data['route']!=family or unit not in ('份','千米','米') or not isinstance(rows,list) or not 2<=len(rows)<=6:
        raise ValueError('行程图分组或单位无效')
    values=[]
    for r in rows:
        nums=[r[k] for k in ('before','ride','after')]
        if any(type(n) not in (int,float) or not math.isfinite(n) or not 0<=n<=1e7 for n in nums) or nums[1]<=0:
            raise ValueError('行程图各段长度无效')
        values.append((label(r['name'],6), *nums))
    length=sum(values[0][1:])
    for i,(_,a,b,c) in enumerate(values):
        if not math.isclose(a+b+c,length,rel_tol=1e-6):
            raise ValueError('各组全程不同')
        if i:
            _,x,y,_=values[i-1]
            if family=='handoff' and not math.isclose(x+y,a,rel_tol=1e-6):
                raise ValueError('放车与取车地点不一致')
            if family=='shuttle' and not (x<a<x+y<a+b):
                raise ValueError('折返方向有误')
    if values[0][1] or values[-1][3]:
        raise ValueError('首末段未对齐')
    return plot(values,unit,family,length)


def plot(values,unit,family,length):
    gap=min(96,246//(len(values)-1))
    h=90+gap*(len(values)-1)
    root=ET.Element('{'+SVG_NS+'}svg',{'viewBox':f'0 0 600 {h}','role':'img',
                    'data-quiz-diagram':'1','aria-label':'往返接送线段图' if family=='shuttle' else '弃车步行线段图'})
    def line(x,y,a,b,dash=False,width=2):
        attrs={'stroke-dasharray':'5 4'} if dash else {}
        _element(root,'line',x1=x,y1=y,x2=a,y2=b,stroke=INK,stroke_width=width,**attrs)
    def dot(x,y):
        _element(root,'circle',cx=x,cy=y,r=3,fill=INK)
    def fmt(n):
        return f'{n:.8g}'+unit
    left,right=120,574
    _text(root,left,19,'起点')
    _text(root,right,19,'终点')
    _text(root,345,19,'实线乘车　虚线步行' if family=='shuttle' else '实线骑车　虚线步行')
    last=None
    for i,(name,a,b,c) in enumerate(values):
        y=58+i*gap
        start=left+round(a/length*(right-left))
        end=left+round((a+b)/length*(right-left))
        _text(root,105,y+6,name or f'第{i+1}组','end')
        for x,z,n,walk in [(left,start,a,True),(start,end,b,False),(end,right,c,True)]:
            if not n:
                continue
            line(x,y,z,y,walk,1.5 if walk else 3)
            if unit:
                _text(root,max(133,min(558,(x+z)/2)),y-9,fmt(n))
        for x in {left,start,end,right}:
            dot(x,y)
        if last:
            px,prev=last
            line(px,y-gap,start,y,False,1.6)
            theta=math.atan2(gap,start-px)
            tip=(start,y)
            wings=[(round(start-11*math.cos(theta+t)),round(y-11*math.sin(theta+t))) for t in (-.38,.38)]
            _element(root,'polygon',points=' '.join(f'{x},{z}' for x,z in [tip,*wings]),fill=INK)
            txt='放车处' if family=='handoff' else '折返'+(fmt(prev-a) if unit else '')
            _text(root,max(164,min(526,(start+px)/2)),y-gap*.60+3,txt,halo=True)
        last=(end,a+b)
    svg=sanitize_svg(ET.tostring(root,encoding='unicode'))
    if not svg:
        raise ValueError('行程图未通过安全检查')
    caption='斜箭头表示车辆返回接人' if family=='shuttle' else '竖箭头表示在同一地点交接自行车'
    if not unit:
        caption+='，仅示意交接关系，不按比例绘制'
    return '<div>'+svg+'<p>'+caption+'。</p></div>'
