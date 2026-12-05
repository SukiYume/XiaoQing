"""Pendo 全局搜索的路由、筛选、分页、详情和异步请求。"""

from tests.helpers.paths import REPOSITORY_ROOT
from tests.helpers.pendo_client_source import assert_pendo_page

SEARCH = REPOSITORY_ROOT / "plugins/pendo/web/static/js/pages/search.js"

SETUP = """
    globalThis.__api = {};
    globalThis.__toastCalls = [];
    globalThis.__unsubscribeCount = 0;
    globalThis.input = {value:'', focus(){}, setSelectionRange(){}};
    globalThis.cards = [];
    globalThis.typeButton = {dataset:{type:'note'}};
    globalThis.category = {dataset:{category:'餐饮', categoryField:'ledger_category', categoryType:'ledger'}};
    globalThis.modals = [];
    globalThis.root = {
        querySelector(selector) { return selector === '#search-input' ? input : {}; },
        querySelectorAll(selector) {
            if (selector === '[data-open-result]') return cards;
            if (selector === '.search-tab[data-type]') return [typeButton];
            if (selector === '.search-chip[data-category]') return [category];
            return [];
        },
    };
    globalThis.submit = text => { input.value = text; return input.onchange(); };
"""


def run_search(script: str) -> None:
    details = {
        "events": "openEventDetail",
        "tasks" : "openTaskModal",
        "ledger": "openDetailModal",
        "notes" : "openNoteViewModal",
        "diary" : "openDiaryViewModal",
    }
    assert_pendo_page(
        SEARCH,
        script,
        SETUP,
        {
            "../components/pagination.js": "export const renderPagination = (_,options) => { globalThis.pager = options; };",
            **{
                f"./{page}.js": f"export const {method} = value => modals.push(['{page}', value]);"
                for page, method in details.items()
            },
        },
    )


def test_search_route_ime_filters_and_pagination() -> None:
    run_search(
        """
        const requests = [];
        __api.get = async (path, params) => {
            requests.push([path, params]);
            return {data: {total: params.page === 1 && requests.length < 5 ? 55 : 1,
                items: [{id:'item', type:'note', title:'<标题>'}, {id:'bad', type:'unknown', title:'坏类型'}]}};
        };
        client.onRouteEnter(new URLSearchParams({q:' 会议 '}));
        assert.equal(requests.length, 0);
        await client.render(root);
        assert.deepEqual(requests[0], ['/search', {q:'会议',page:1,page_size:20}]);
        assert.match(root.innerHTML, /&lt;标题&gt;/);
        assert.doesNotMatch(root.innerHTML, /坏类型/);

        input.value = '餐饮';
        await input.onkeydown({key:'Enter',isComposing:true,preventDefault(){assert.fail();}});
        assert.equal(requests.length, 1);
        await input.onkeydown({key:'Enter',isComposing:false,preventDefault(){}});
        await input.onchange();
        assert.equal(requests.length, 2);
        await category.onclick();
        assert.deepEqual(requests.at(-1)[1], {
            q:'餐饮',page:1,page_size:20,type:'ledger',ledger_category:'餐饮',
        });
        await typeButton.onclick();
        category.dataset = {category:'学习', categoryField:'category'};
        await category.onclick();
        assert.deepEqual(requests.at(-1)[1], {
            q:'餐饮',page:1,page_size:20,type:'note',category:'学习',
        });
        await pager.onChange(3);
        assert.deepEqual(requests.slice(-2).map(row => row[1].page), [3,1]);
        await input.onkeydown({key:'Escape',preventDefault(){}});
        assert.doesNotMatch(root.innerHTML, /&lt;标题&gt;/);
        client.destroy();
        assert.equal(__unsubscribeCount,1);
        """
    )


def test_search_latest_query_wins_and_destroy_ignores_late_results() -> None:
    run_search(
        """
        const pending = [];
        __api.get = () => new Promise(resolve => pending.push(resolve));
        const result = title => ({data:{total:1,items:[{id:'id',type:'note',title}]}});
        await client.render(root);
        const old = submit('旧');
        await submit('旧');
        const latest = submit('新');
        assert.equal(pending.length, 2);
        pending[1](result('新结果')); await latest;
        const visible = root.innerHTML;
        assert.match(visible, /新结果/);
        pending[0](result('旧结果')); await old;
        assert.equal(root.innerHTML, visible);

        const late = submit('迟到');
        client.destroy(); root.innerHTML = '已关闭';
        pending[2](result('迟到结果')); await late;
        assert.equal(root.innerHTML, '已关闭');
        assert.deepEqual(__toastCalls, []);
        """
    )


def test_search_cards_open_current_detail_using_the_original_id_and_type() -> None:
    run_search(
        """
        const types = ['event','task','ledger','note','diary'];
        const items = types.map(type => ({type,id:type+'/a b?',title:'旧标题'}));
        cards.push(...items.map(item => ({dataset:{openResult:item.id}})));
        const paths = [];
        __api.get = async path => {
            paths.push(path);
            if (path === '/search') return {data:{total:5,items}};
            return {data:{id:'wrong-id',type:'wrong-type',title:'最新标题'}};
        };
        client.onRouteEnter(new URLSearchParams({q:'查找'}));
        await client.render(root);
        for (const card of cards) await card.onclick();
        assert.deepEqual(paths, ['/search', ...items.slice(1).map(item => '/items/'+encodeURIComponent(item.id))]);
        assert.deepEqual(modals.map(([page]) => page), ['events','tasks','ledger','notes','diary']);
        assert.equal(modals[0][1], items[0].id);
        for (const [index,[, detail]] of modals.slice(1).entries()) {
            assert.deepEqual([detail.id, detail.type, detail.title],
                [items[index+1].id, items[index+1].type, '最新标题']);
        }
        """
    )
