"""Build compact game rows from one release query, without database calls per cell."""
from .domain import norm, PRIORITIES


def group_rows(releases, sort='title', descending=False):
    groups = {}
    for row in releases:
        groups.setdefault(row['work_id'], []).append(row)
    result = []
    for members in groups.values():
        row = dict(members[0])
        row['members'] = members
        row['is_group'] = len(members)>1
        row['release_title'] = row['title']
        row['title'] = row['canonical_title']
        if row['is_group']:
            row['id'] = None
            for key in ('qty','own_rows','cost_unknown','market_unknown'):
                row[key] = sum(r[key] for r in members)
            for key in ('cost_total','market_total','cost_min'):
                values = [r[key] for r in members if r[key] is not None]
                row[key] = (min(values) if key=='cost_min' else sum(values)) if values else None
            row['wanted'] = any(r['wanted'] for r in members)
            for key in ('platform','region','edition','version_kind','priority','availability_status','max_comfort_price_cents'):
                values = list(dict.fromkeys(r[key] for r in members))
                row[key] = values[0] if len(values)==1 else None
            row['conditions'] = ','.join(sorted({c for r in members for c in r['conditions'].split(',') if c}))
            row['notes'] = '';row['wishlist_notes'] = ''
            row['price_imported_at'] = max((r['price_imported_at'] or '' for r in members),default='')
        if row['is_group']:
            jp_values=[r.get('jp_price_sort') for r in members if r.get('jp_price_sort') is not None]
            row['jp_price_sort']=min(jp_values) if jp_values else None
        result.append(row)
    def key(row):
        field = 'qty' if sort=='owned' else sort+'_sort' if sort in ('jp_price','extra_info') else sort
        value = row.get(field)
        if field=='priority':value = list(PRIORITIES).index(value) if value in PRIORITIES else None
        if isinstance(value,str):value = norm(value)
        return (value is not None, value if value is not None else '', row['canonical_sort'],row['work_id'])
    result.sort(key=key,reverse=descending)
    return result


def tree_groups(releases, sort='title', descending=False):
    """A single release is directly actionable; only multiple releases need a parent."""
    groups=group_rows(releases,sort,descending)
    for group in groups:
        group.update(depth=0,node_key=group['work_id'] if group['is_group'] else ('release',group['id']))
        if len(group['members'])>1:
            group['jp_price']='По релизам'
            group['jp_tooltip']='Разверните игру: цена относится к конкретному релизу и комплектности.'
            group['extra_info']=group['extra_summary']='Сведения доступны в строках релизов.'
    return groups


def series_sections(groups, sort='title', descending=False):
    """Interleave real series and standalone works; never make catch-all buckets."""
    sections={}
    roots=[]
    for group in groups:
        uid=group.get('series_uid')
        if not uid:
            roots.append(group);continue
        key='series:'+uid
        if key not in sections:
            title=group['series_title']
            sections[key]=dict(group,title=title,canonical_title=title,canonical_sort=norm(title),
                               work_id=None,node_key=key,is_series=True,depth=0,children=[],members=[])
        section=sections[key];section['children'].append(group);section['members'].extend(group['members'])
    for section in sections.values():
        members=section['members']
        if len(section['children'])==1:
            roots.append(section['children'][0]);continue
        section.update(id=None,is_group=True)
        section['children'].sort(key=lambda g:(g.get('work_order',0),g['canonical_sort']))
        roots.append(section)
        section['jp_price']='По релизам';section['jp_tooltip']='Цены показаны у конкретных релизов.';section['extra_info']=section['extra_summary']='Сведения доступны у конкретных релизов.'
        for key in ('qty','own_rows','cost_unknown','market_unknown'):
            section[key]=sum(r[key] for r in members)
        for key in ('cost_total','market_total','cost_min'):
            values=[r[key] for r in members if r[key] is not None]
            section[key]=(min(values) if key=='cost_min' else sum(values)) if values else None
        for key in ('platform','region','edition','version_kind','priority','availability_status','max_comfort_price_cents'):
            values={r[key] for r in members};section[key]=next(iter(values)) if len(values)==1 else None
        section['wanted']=any(r['wanted'] for r in members)
        values=[r.get('jp_price_sort') for r in members if r.get('jp_price_sort') is not None]
        section['jp_price_sort']=min(values) if values else None
        section['notes']='';section['wishlist_notes']=''
        section['conditions']=','.join(sorted({c for r in members for c in r['conditions'].split(',') if c}))
    def key(row):
        field='qty' if sort=='owned' else sort+'_sort' if sort in ('jp_price','extra_info') else sort
        value=row.get(field)
        if field=='priority':value=list(PRIORITIES).index(value) if value in PRIORITIES else None
        if isinstance(value,str):value=norm(value)
        return (value is not None,value if value is not None else '',row['canonical_sort'])
    return sorted(roots,key=key,reverse=descending)
