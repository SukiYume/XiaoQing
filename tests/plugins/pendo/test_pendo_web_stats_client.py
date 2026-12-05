"""Pendo 统计页面的图表、日期和币种查询、并发加载及销毁。"""

from tests.helpers.paths import REPOSITORY_ROOT
from tests.helpers.pendo_client_source import assert_pendo_page

STATS = REPOSITORY_ROOT / "plugins/pendo/web/static/js/pages/stats.js"

SETUP = """
    globalThis.calls = [];
    globalThis.__toastCalls = [];
    globalThis.respond = async () => ({data:{}});
    globalThis.__api = {get(path, params = {}) {
        calls.push({path, params});
        return respond(path, params);
    }};
    globalThis.nodes = Object.fromEntries(['currency','currency-apply','custom-start','custom-end','custom-apply']
        .map(name => [name,{value:''}]));
    globalThis.groups = ['all','events','tasks','ledger','notes','diary'].map(chartGroup => ({
        dataset:{chartGroup}, setAttribute(name,value){ this[name]=value; },
    }));
    globalThis.sections = groups.map(button => ({dataset:{chartSection:button.dataset.chartGroup}}));
    globalThis.ranges = Object.fromEntries(['week','month','quarter','year','all','custom'].map(range => [range,{dataset:{range}}]));
    globalThis.root = {
        querySelector(selector) { return selector.startsWith('#stats-') ? nodes[selector.slice(7)] || null : null; },
        querySelectorAll(selector) {
            if (selector === '[data-chart-group]') return groups;
            if (selector === '[data-chart-section]') return sections;
            if (selector === '.stats-range-btn[data-range]') return Object.values(ranges);
            return [];
        },
    };
"""


def test_stats_charts_use_finite_values_and_keep_selected_group_after_refresh():
    assert_pendo_page(
        STATS,
        """
        globalThis.respond = async path => {
            if (path === '/stats/ledger') return {data:{expense_by_category:[null,{category:'<分类>',total:7}]}};
            if (path === '/stats/diary/overview') return {data:{
                summary:{entry_count:2, period_longest_streak:12,total_words:2400},
                cadence_granularity:'day',cadence:[{label:'2026-05-20',words:1200,mood:'happy'}],
                template_usage:[{template_id:'<模板>',count:2}],mood_breakdown:[{mood:'happy',count:2}],
            }};
            if (path === '/config/diary/moods') return {data:{mood_labels:{happy:'开开心心'}}};
            if (path === '/stats/activity-heatmap') return {data:{year:2026,days:[
                {date:'2026-01-01',count:0,ledger:Infinity},{date:'2026-01-02',count:2,note:2}]}};
            return {data:{}};
        };
        await client.render(root);
        assert.match(root.innerHTML, /&lt;分类&gt;/);
        assert.match(root.innerHTML, /&lt;模板&gt;/);
        assert.match(root.innerHTML, /开开心心/);
        assert.match(root.innerHTML, />12</);
        assert.doesNotMatch(root.innerHTML, /<分类>|<模板>|Infinity|NaN/);
        groups[3].onclick();
        assert.deepEqual(sections.map(section => section.hidden), [true,true,true,false,true,true]);
        await ranges.week.onclick();
        assert.match(root.innerHTML, /data-chart-group="ledger" aria-pressed="true"/);
        groups[0].onclick();
        assert.ok(sections.every(section => !section.hidden));
    """,
        SETUP,
    )


def test_stats_custom_range_validates_input_and_forwards_consistent_dates():
    assert_pendo_page(
        STATS,
        """
        await client.render(root);
        await ranges.custom.onclick();
        calls.length=0;
        nodes['custom-start'].value='2026-02-30';
        nodes['custom-end'].value='2026-05-20';
        await nodes['custom-start'].onkeydown({key:'Enter',isComposing:true,preventDefault(){assert.fail();}});
        await nodes['custom-apply'].onclick();
        assert.match(__toastCalls.at(-1)[0], /有效日期/);
        nodes['custom-start'].value='2026-05-21';
        await nodes['custom-apply'].onclick();
        assert.match(__toastCalls.at(-1)[0], /开始日期不能晚于结束日期/);
        assert.equal(calls.length,0);
        nodes['custom-start'].value='2026-04-01';
        await nodes['custom-apply'].onclick();
        await nodes['custom-apply'].onclick();
        assert.equal(calls.length,8);
        const byPath = Object.fromEntries(calls.map(call => [call.path,call.params]));
        for (const module of ['ledger','events','tasks']) {
            assert.equal(byPath['/stats/'+module].range, '2026-04-01..2026-05-20');
        }
        for (const module of ['diary','notes']) {
            const params=byPath['/stats/'+module+'/overview'];
            assert.deepEqual([params.start_date,params.end_date],['2026-04-01','2026-05-20']);
        }
    """,
        SETUP,
    )


def test_stats_all_range_resolves_five_modules_and_uses_selected_currency():
    assert_pendo_page(
        STATS,
        """
        const pending=[];
        globalThis.respond = (path,options) => path === '/items/date-bounds'
            ? new Promise(resolve => pending.push({options,resolve})) : {data:{}};
        await client.render(root);
        calls.length=0;
        const load=ranges.all.onclick();
        assert.deepEqual(pending.map(call=>call.options.type),['ledger','note','diary','task','event']);
        assert.equal(calls.length,5);
        pending.forEach(({resolve},i) => resolve({data:{start:'2026-04-0'+(i+1),end:'2026-05-20'}}));
        await load;
        const byPath = Object.fromEntries(calls.slice(5).map(call=>[call.path,call.params]));
        assert.equal(byPath['/stats/ledger'].start_date,'2026-04-01');
        assert.equal(byPath['/stats/notes/overview'].start_date,'2026-04-02');
        assert.equal(byPath['/stats/diary/overview'].start_date,'2026-04-03');
        assert.equal(byPath['/stats/tasks'].range,'2026-04-04..2026-05-20');
        assert.equal(byPath['/stats/events'].range,'2026-04-05..2026-05-20');

        globalThis.respond = () => ({data:{}});
        calls.length=0;
        nodes.currency.value='usd';
        await nodes['currency-apply'].onclick();
        await nodes['currency-apply'].onclick();
        assert.equal(calls.length,13);
        assert.deepEqual(calls.filter(call=>call.params.currency).map(call=>[call.path,call.params.currency]),
            [['/items/date-bounds','USD'],['/stats/ledger','USD'],['/stats/ledger/comparison','USD']]);
        nodes.currency.value='bad currency';
        await nodes['currency-apply'].onclick();
        assert.equal(calls.length,13);
        assert.match(__toastCalls.at(-1)[0],/三位币种/);
    """,
        SETUP,
    )


def test_stats_switches_range_during_load_and_ignores_results_after_destroy():
    assert_pendo_page(
        STATS,
        """
        const pending=[];
        globalThis.respond = path => new Promise(resolve => pending.push(marker => resolve({
            data: path === '/stats/ledger' ? {expense_by_category:[{category:marker,total:5}]} : {},
        })));
        const old=client.render(root);
        const latest=client.render(root);
        assert.equal(pending.length,16);
        pending.slice(8,16).forEach(finish=>finish('新统计')); await latest;
        const visible=root.innerHTML;
        assert.match(visible,/新统计/);
        pending.slice(0,8).forEach(finish=>finish('旧统计')); await old;
        assert.equal(root.innerHTML,visible);
        const late=ranges.year.onclick();
        await ranges.year.onclick();
        assert.equal(pending.length,24);
        client.destroy(); root.innerHTML='下一页';
        pending.slice(16).forEach(finish=>finish('迟到')); await late;
        assert.equal(root.innerHTML,'下一页');

        globalThis.respond = () => { throw new Error('数据暂缺'); };
        await client.render(root);
        assert.match(__toastCalls.at(-1)[0],/加载统计失败.*数据暂缺/);
        globalThis.respond = () => ({data:{}});
        await client.render(root);
        assert.doesNotMatch(root.innerHTML,/正在加载统计视图/);
    """,
        SETUP,
    )
