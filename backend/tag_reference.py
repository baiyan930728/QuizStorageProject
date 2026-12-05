"""Bounded local retrieval of optional classification guidance; no model calls."""
from collections import Counter
from functools import lru_cache
import html
import json
import math
import os
import re

POLICY = ('以下是本机筛选的分类参考，可能不完整或有边界争议，不是标准答案或强制规则。'
          '以实际题意、数学条件和解法为准；允许同一一级类下多个二级标签共存，也可选择完整目录中未附说明的标签。'
          '参考中的排除表述不能机械用于禁止合理的多标签；例题仅用于比较题型，不得当成本题答案。')


def normalize(text):
    text=html.unescape(re.sub(r'<[^>]*>','',text)).lower()
    return re.sub(r'[^\u4e00-\u9fff0-9a-z]', '',text)


def grams(text):
    return {text[i:i+2] for i in range(len(text)-1)}


@lru_cache(maxsize=8)
def index(serialized):
    records=json.loads(serialized)
    df=Counter(g for r in records for g in grams(normalize(r['name']+' '+r['definition'])))
    return records,df


def reference_context(drafts,catalog):
    if os.environ.get('QUIZ_TAG_REFERENCE','1').lower() in ('0','false','off'):
        return ''
    try:limit=max(0,min(3000,int(os.environ.get('QUIZ_TAG_REFERENCE_MAX_CHARS','1800'))))
    except ValueError:limit=1800
    if limit<160:return ''
    records=[]
    for primary,tags in catalog.items():
        for tag in tags:
            ref=tag.get('reference') or {}
            definition=tag.get('description') or ref.get('definition','')
            if definition:
                records.append({'primary':primary,'name':tag['name'],'definition':definition[:300],
                                'boundary':ref.get('boundary',''),'examples':ref.get('examples',[]),
                                'caution':ref.get('caution','')})
    if not records:return ''
    records,df=index(json.dumps(records,ensure_ascii=False,sort_keys=True))
    query=normalize(' '.join(str(d.get(k,''))[:12000] for d in drafts for k in ('stemHtml','rawText','answerReference')))
    if len(query)<3:return ''
    q=grams(query);ranked=[]
    for r in records:
        name=normalize(r['name']);definition=normalize(r['definition'])
        score=sum(math.log(1+len(records)/(1+df[g])) for g in sorted(q & grams(definition)))
        score+=3*sum(math.log(1+len(records)/(1+df[g])) for g in sorted(q & grams(name)))
        if len(name)>1 and name in query:score+=18
        if r['name']=='S-T图' and ('路程' in query and '时间' in query and any(s in query for s in ('横坐标','纵坐标','图像','折线','st图'))):score+=30
        if r['name']=='定义新运算' and any(s in query for s in ('规定一种运算','定义运算','运算规则','符号运算','新运算')):score+=30
        if r['name']=='多次相遇' and any(s in query for s in ('第二次相遇','再次相遇','第三次相遇')):score+=24
        if r['name']=='比例行程' and any(s in query for s in ('速度比','速度之比','路程之比','时间之比')):score+=18
        # Tiny generic overlaps are insufficient grounds to send more context.
        if score>=10 and len(q & grams(name+' '+definition))>=2:ranked.append((score,r))
    ranked.sort(key=lambda pair:(-pair[0],pair[1]['primary'],pair[1]['name']))
    selected=[]
    for score,r in ranked[:4]:
        entry={'一级类':r['primary'],'标签':r['name'],'说明':r['definition']}
        if r['caution']:entry['注意']=r['caution'][:180]
        trial=json.dumps(selected+[entry],ensure_ascii=False,separators=(',',':'))
        if len(trial)<=limit:selected.append(entry)
    # Only close competing labels need extra boundary/example material.
    ambiguous=len(ranked)>1 and ranked[1][0]>=ranked[0][0]*.8
    if ambiguous:
        by_key={(r['primary'],r['name']):r for _,r in ranked}
        for i,entry in enumerate(selected):
            r=by_key[(entry['一级类'],entry['标签'])]
            detailed=dict(entry)
            if r['boundary']:detailed['区别参考']=r['boundary'][:180]
            if i==0 and r['examples']:
                example=re.split(r'答案[：:]|解法[：:]|要点[：:]',r['examples'][0])[0].strip()
                if example:detailed['题型示例']=example[:180]
            trial=selected[:i]+[detailed]+selected[i+1:]
            if len(json.dumps(trial,ensure_ascii=False,separators=(',',':')))<=limit:selected=trial
    return json.dumps(selected,ensure_ascii=False,separators=(',',':')) if selected else ''
