# 小青 · 设定集原画档案

图稿由内置 GPT Image 逐张绘制。PNG 保留生成尺寸，书用 WebP 以质量 96 编码。每轮按所列顺序输入参考图。下文的“前一轮”指同一编号上一次生成的 PNG。参考目录相对仓库根目录。以 R01、R02 定比例，以 R05 定连衣裙，以标准版 04、05 定头部与服装细节。

在 Pillow 副本上用颅顶至下巴的高度作等距横线，另标鞋底。像素坐标自上向下，忽略呆毛和鞋下阴影。全身比值为 (鞋底 − 颅顶) ÷ (下巴 − 颅顶)，坐姿与步行按图上垂直投影记录。背视下巴按同排正侧面的基线估测。逐幅并看原图与标尺，按比例、左右、面容、色调、服饰道具、解剖洁净度和构图余量检查。标准版范围 5.75–6.25，Q 版 2.65–2.95。半身记录可见头高，局部、静物与场景只评适用项。多视图依从左到右、从上到下排列。

以下公用段保留原文。把每条提示词中的方括号标记整行替换为对应段落即可还原输入。

**[lock]**

```text
Identity lock — the user's original XiaoQing, 20-year-old female sophomore astronomy student. Smoky low-chroma gray lavender #898193 full round chin-length bob with soft flipped ends, segmented bangs exposing a little triangle of forehead. Exactly ONE fine low ahoge curving toward HER right (image left in front and 3/4, image right from behind). One tiny low tied outward-flicking tuft with a simple dark brown band BELOW AND BEHIND HER RIGHT EAR ONLY (viewer left in front, right-facing profile and 3/4, viewer right on rear view), one curved longer cheek lock to collar on that side. No second tie. Broad soft cheeks, short rounded chin, dot nose, bold curved black upper lashes, big oval blue eyes #649CBD with dark slate tops, light blue lower pools, round glints, warm peach skin #F4D2BC and faint diagonal blush. No makeup, pointed jaw or bright purple. Matching matte antique gold #D8AA59 round studs with small ring and 10 mm dangling five-point star on both ears, far ear may hide under hair. Design color keys when present: cardigan #52627C, pleats #555461, blouse and socks #F4EBDD, cocoa bow and loafers #806457, summer mist blue #9EB3C8. Notebook when specified: A5 navy #30374B cloth hardback, fine gilt border and centered gold Saturn with rings, cream page block, narrow ochre ribbon, no binding rings.
```

**[base]**

```text
Campus uniform: cream pointed cotton collar tucked shirt, wide cocoa two-tailed bow, open dropped-shoulder dusty blue hip-length rib-trim cardigan, two low square patch pockets, exactly FOUR small matte brown buttons on her left placket (viewer right in front) spaced waist to hem, buttonholes opposite, charcoal violet knee-length pleated skirt, ivory ankle socks, flat brown penny loafers.
```

**[style]**

```text
Quiet Japanese animation model-book illustration on uniform warm ivory #FAF6F0 paper, delicate fine warm dark brown ink contours, restrained flat cel shade, very slight printed paper fiber texture, soft muted midtones, matte, no hard black, pure white, oily highlights, frame, watermark or extraneous text. Preserve the supplied original drawings' exact line character.
```

**[dress]**

```text
Match the reference dress exactly: ivory tea dress, round neck, fine vertical pintucks and line of small buttons on bodice, short puff sleeves with bands, thin mist blue waist ribbon bow with two trailing ends, three gathered accordion-pleated tiers to just below knee, narrow mist blue piping, embroidered mist-blue and antique gold stars and fine dotted constellation paths above scalloped lace hem. Light mist blue #9EB3C8 knit cardigan draped over shoulders, sleeves knotted on chest with hanging ribbed cuffs, back panel falling naturally behind waist. Bare ankles, warm brown single-strap buckle Mary Janes.
```

## A01 · `assets/cover-art.png`

| 稿件 | 颅顶 / 下巴 / 鞋底（px） | 头高（px） | 头身 | 头高占比 |
| --- | --- | --- | --- | --- |
| A01a | 204 / 551 / — | 347 | — | — |
| A01b 定稿 | 533 / 826 / — | 293 | — | — |

**定稿检查**　半身至裙部，原画呆毛起点约 y502。A4 按宽等比铺满、贴底裁去顶部约 88 px，书名净空约 28.6%。单扎、耳星与低弧均在画左，蓝眼圆颊保留暖边光。双手自然抱书，金边和织带清楚，右侧白木座道布森完整。无字无框。

**A01a**　`docs/character-design/local/raw-png/sheets/standard/01-key-visual.png` → `docs/character-design/local/raw-png/sheets/standard/02-turnaround.png` → `docs/character-design/local/raw-png/sheets/standard/08-summer-dress.png` → `docs/character-design/local/raw-png/sheets/standard/04-head-details.png` → `docs/character-design/local/raw-png/sheets/standard/05-wardrobe-props.png`

```text
Use case: identity-preserve. Transform #1 into a stunning full bleed fine art COVER illustration, vertical 2:3. No letters, symbols, borders or printed matter. #1 and #2 are model authority, #3 the rendering finish only, #4 face and hair, #5 outfit and book. Her astronomy club roof at dusk. Reserve the upper 28 percent as uninterrupted deep indigo blue night sky, subtly textured with only a scattering of pinprick stars for later book typography. Glowing horizontal apricot orange sunset near horizon low in frame, ribbons of soft clouds, tiny campus lights and layers of trees far beyond the railing. Slight breeze, warm light on edges of hair, soft cool bounced blue shadows on knit. Painterly atmospheric anime background in restrained watercolour, delicate crisp cel character with a very slight warm printed grain.
Foreground large original student slightly left of center from mid-thigh to head, body toward image right and glancing gently back at reader with a warm smile. Same right ear, tuft and single low curved forelock on viewer LEFT as #1. Eyes warm and luminous, soft and familiar. One forearm hugging closed navy book with golden Saturn facing us, other hand gently resting on book. Her pleated skirt runs off bottom edge naturally. Natural 6-head anatomy, intimate three-quarter American shot. To the right behind her a clear white Dobsonian reflector telescope with a long cylindrical open tube tilted up and to the right on a white low wooden rocker box base, side eyepiece, no tripod. Carefully compose for a book jacket. Keep upper sky empty above hair, lower edge quiet. No type.
[lock]
[base]
```

**A01b**　前一轮 A01a → `docs/character-design/local/raw-png/sheets/standard/01-key-visual.png` → `docs/character-design/local/raw-png/sheets/standard/04-head-details.png`

```text
Use case: identity-preserve. Reframe the first picture for a book cover. **Extend the indigo sky at top, move whole scene DOWN by 265 pixels. The entire TOP THIRD must be dark empty blue sky**. Place highest tip of hair at y=440 (not y=170) on a 1024x1536 portrait. Keep the big character, same hands and face and everything from reference 1, just move her down leaving less skirt visible and a large, uninterrupted dark sky across the full width at the top. Move the telescope slightly in from the right and ensure its white wooden base is still on page. No lettering. Retain the original warm sunset and soft printed anime style, fine brown inks, cel shadows. 2 is costume and three-quarter look reference, 3 same round cheeks, blue eyes, hair and right ear. Same friendly glance back, hugging the Saturn book. 2:3 portrait, natural 6 head adult American shot framed to upper thighs. Edge to edge art.
[lock]
[base]
```

## A02 · `assets/back-cover-vignette.png`

**定稿检查**　方幅暖纸，右页有铅笔土星。跨页纸口与书脊相接，深蓝封皮在下，单枚耳坠、木铅笔、银杏叶和赭色织带相互分开。四边完整，无人像与文字。

**A02a**　`docs/character-design/local/raw-png/sheets/standard/05-wardrobe-props.png` → `docs/character-design/local/raw-png/sheets/standard/04-head-details.png` → `docs/character-design/local/raw-png/sheets/standard/01-key-visual.png`

```text
Use case: stylized-concept. Create a square 1:1 quiet still life plate for an art book half-title. Recompose only the notebook and earring from these references into a delicate isolated still life on empty warm ivory paper. NO PEOPLE, no hands, no clothes. Reference 1 is exact notebook, 2 is the tiny earring, 3 is style only. From a slightly elevated view, an open A5 navy #30374B fine gold-edged cloth hardcover observation notebook on the diagonal, ruled warm cream pages with a delicate and accurate hand pencil sketch of Saturn with rings across the right page, light hatching and a few tiny dots, no handwriting. A thin warm ochre woven bookmark ribbon emerges from the spine. One single matte antique gold #D8AA59 five-point star drop earring with a round ear stud and tiny link beside the book, one simple sharpened wooden 2B graphite pencil and one pressed golden ginkgo leaf. Delicate natural cast shadows close to objects, off-white fading at edge, graceful asymmetry, plenty of paper all around. No words or numbers anywhere.
[style]
```

**A02b**　前一轮 A02a → `docs/character-design/local/raw-png/sheets/standard/05-wardrobe-props.png`

```text
Use case: precise-object-edit. Correct the left side of the open book in square still life 1. Remove the spurious extra dark blue cover lying across the left page and replace it with the rest of the plain cream ruled left page, so the ONE open observation notebook is constructed correctly, two full cream pages meeting at the central crease, with the dark blue cover edge peeking out BENEATH the open book like the open example in image 2. Retain the art on the right page: the delicate graphite Saturn sketch. Keep everything else in image 1 in place: same single earring, simple sharpened 2B wood pencil, ginkgo leaf, ochre woven bookmark emerging from center fold, warm ivory background. No text or handwriting. 1:1 square.
[style]
```

## A03 · `assets/proportion-hands-feet.png`

**定稿检查**　局部图，四种手势与两组鞋袜。挥手五指分开，握书时拇指在封底侧，握笔和上指均有支撑。罗纹袖口、土星烫金、鞋底外轮廓、袜口、裸踝扣带分明。暖纸底，指尖完整，纸上为试笔线。

**A03a**　`docs/character-design/local/raw-png/sheets/standard/01-key-visual.png` → `docs/character-design/local/raw-png/sheets/standard/02-turnaround.png` → `docs/character-design/local/raw-png/sheets/standard/08-summer-dress.png` → `docs/character-design/local/raw-png/sheets/standard/04-head-details.png` → `docs/character-design/local/raw-png/sheets/standard/05-wardrobe-props.png`

```text
Use case: identity-preserve. Make a new horizontal 3:2 technical detail plate of HANDS and SHOES ONLY for the given original model, no faces, no full figure, no labels. Refs 1-2 adult anatomy and gesture, 3 Mary Jane strap, 4 line quality, 5 material references. On the left two thirds a balanced 2 by 2 array of FOUR separate natural hand close-ups, with the wrist emerging from a soft muted blue ribbed sleeve cuff. (1) open palm wave with exactly five relaxed separated fingers as in 1, (2) holding the spine of her closed navy gold Saturn notebook lightly, (3) holding a sharpened wooden 2B pencil naturally in tripod grip as she writes on cream paper, (4) one index finger pointing up in explanation other fingers curled. On the right third two distinct shoe studies: (5) above a brown penny loafer in 3/4 view with ivory ribbed ankle sock and a smaller underside silhouette of the brown sole beside it, (6) below a warm brown Mary Jane in profile on a bare ankle showing tidy ankle strap and tiny buckle as in 3. Clear space around all elements. No cut-off fingers or shoes. Draw no head or face. Use only these hand, shoe and prop details from the following model specifications.
[lock]
[style]
```

## A04 · `assets/lighting-color-script.png`

| 稿件 | 颅顶 / 下巴 / 鞋底（px） | 头高（px） | 头身 | 头高占比 |
| --- | --- | --- | --- | --- |
| A04a 定稿 · 1 | 32 / 320 / — | 288 | — | — |
| A04a 定稿 · 2 | 32 / 320 / — | 288 | — | — |
| A04a 定稿 · 3 | 544 / 832 / — | 288 | — | — |
| A04a 定稿 · 4 | 544 / 832 / — | 288 | — | — |

**定稿检查**　等分 2×2 半身，四格头高约 288 px。微笑、蓝眼、画左耳星与侧束、呆毛、领结位置逐格相合。教室日光、宿舍暖灯、天台晚霞、冷月分别用窗光、灯罩、暖轮廓和蓝色反光辨认。画面洁净，呆毛完整。

**A04a**　`docs/character-design/local/raw-png/sheets/standard/01-key-visual.png` → `docs/character-design/local/raw-png/sheets/standard/02-turnaround.png` → `docs/character-design/local/raw-png/sheets/standard/08-summer-dress.png` → `docs/character-design/local/raw-png/sheets/standard/04-head-details.png` → `docs/character-design/local/raw-png/sheets/standard/05-wardrobe-props.png`

```text
Use case: lighting-weather. New anime color script for the attached original heroine, horizontal 3:2 landscape. EXACT 2x2 equal panels, edge to edge, no borders or lettering. SAME repeated head and upper torso portrait with entire ahoge visible to mid chest in the 4 rectangles. Same gentle closed smile and relaxed shoulders; exact same right-facing three quarter smiling face and hair on all four; uniform navy cardigan, blouse and bow as ref 1. Head centered in each panel, ample space and background visible on either side. Copy the same composition verbatim across quadrants, ONLY vary light and softly detailed surroundings:
upper left clear neutral sun from physics classroom window; upper right intimate amber warm yellow desk lamp in dorm room with shelves; lower left orange-pink apricot sunset rimlight at rooftop railing; lower right cool deep blue moonlight under stars on dark rooftop, silver crescent moon. Distinct color casts and luminous atmosphere, keep same identifiable blue eyes and gold earring. Quiet warm dark ink and very delicate soft textured print cel shading. #1-2 uniform and model, #3 rendering only, #4 face details, #5 clothes. No book, no hands, no text, no watermarks.
[lock]
[base]
```

## A05 · `assets/wardrobe-home-casual.png`

| 稿件 | 颅顶 / 下巴 / 鞋底（px） | 头高（px） | 头身 | 头高占比 |
| --- | --- | --- | --- | --- |
| A05a 定稿 · 1 | 61 / 219 / 989 | 158 | 5.873 | 17.03% |
| A05a 定稿 · 2 | 61 / 219 / 988 | 158 | 5.867 | 17.04% |
| A05a 定稿 · 3 | 62 / 219 / 989 | 157 | 5.904 | 16.94% |

**定稿检查**　睡衣、掌机帽衫和针织旅行装依次排列，颅顶与鞋底各差 1 px，下巴 y219。肩约 y253，腰位由水平线与整幅体态参照，宽上衣遮住腰头。三次单扎都在画左，蓝眼与暖纸画风一致。保留睡衣星坠。土星暗纹、双手持机、斜挎带和鞋履完整。

**A05a**　`docs/character-design/local/raw-png/sheets/standard/07-variants.png` → `docs/character-design/local/raw-png/sheets/standard/02-turnaround.png` → `docs/character-design/local/raw-png/sheets/standard/01-key-visual.png` → `docs/character-design/local/raw-png/sheets/standard/04-head-details.png` → `docs/character-design/local/raw-png/sheets/standard/08-summer-dress.png`

```text
Use case: identity-preserve. Redress the three drawings of the original student in reference 1 as a NEW casual wardrobe lineup. Keep the EXACT size of head and body in 1. Replace costumes, remove books, waving hands, and all lettering. The three stand in one row, three symmetric evenly spaced columns with shared crown, chin, shoulder, waist, shoes strictly level, neutral front to slight 3/4 toward viewer right, soft closed smile. 3:2 landscape. Exact natural adult SIX HEAD figure (16.67% head from dome to jaw, y=63 to y=214 if feet y=969 on 1024 high page). Faint horizontals on blank paper. Entire poses including feet inside with clear margins. Uniform proportions from 2 & 3. Face as in 4. Reference 5 is finishing style.
LEFT: cream soft cotton button-front pajama shirt with thin navy piping and sparse tiny dark blue Saturns and stars, matching full pajama trousers, pale gray blue soft house slippers, slightly looser bob ends. Keep star earrings. MIDDLE: loose muted mist teal pullover hoodie with ivory pointed shirt collar peeking out, dark gray slacks, soft indoor shoes; she holds a plum-purple handheld game console in both hands at stomach level. RIGHT: warm ivory cable-knit cardigan over a dark navy pointed collar shirt, calf-length charcoal gray flowing skirt, brown short lace boots, brown canvas crossbody messenger bag with diagonal strap. Both outer poses with relaxed hands at sides. No words or labels anywhere.
[lock]
[style]
```

## A06 · `assets/wardrobe-winter-and-dress-back.png`

| 稿件 | 颅顶 / 下巴 / 鞋底（px） | 头高（px） | 头身 | 头高占比 |
| --- | --- | --- | --- | --- |
| A06a 定稿 · 1 | 62 / 220 / 988 | 158 | 5.861 | 17.06% |
| A06a 定稿 · 2 | 62 / 219 / 987 | 157 | 5.892 | 16.97% |
| A06a 定稿 · 3 | 64 / 217 / 985 | 153 | 6.020 | 16.61% |

**定稿检查**　冬装正面、裙装背面和右侧面。颅顶跨度 2 px，肩约 y251，侧腰带 y397，鞋底跨度 3 px。正侧下巴 y220 / 217，背视按共线估计。背面单扎和呆毛均在画右，侧面露右星坠。披肩后摆过腰，系袖、细带、三层褶、星绣及波边连续。冬装三枚牛角扣、格纹围巾、手脚均完整。

**A06a**　`docs/character-design/local/raw-png/book/wardrobe-home-casual.png` → `docs/character-design/local/raw-png/sheets/standard/08-summer-dress.png` → `docs/character-design/local/raw-png/sheets/standard/02-turnaround.png` → `docs/character-design/local/raw-png/sheets/standard/04-head-details.png` → `docs/character-design/local/raw-png/sheets/standard/01-key-visual.png`

```text
Use case: identity-preserve. Redraw image 1 as a new 3:2 wide three-column ANIMATION WARDROBE reference sheet, three DIFFERENT VIEWS! Keep its gentle ink and identical size and proportions of the same 20 year old. Shared horizontals, align across all three: crown y=62, chin y=217, shoulders y=252, waist y=400, soles y=988 on 1024 high page. EXACTLY six heads tall. Orthographic full bodies with empty hands down and clear paper between. 2 is authoritative dress, 3 body angles, 4 exact hair directions, 5 identity. No labels, no letters.
LEFT THIRD: front standing winter outfit, dusty deep navy blue mid-thigh wool duffel coat with distinctive horn toggle fasteners, muted warm brown plaid scarf with fringe, dark charcoal opaque tights, brown lace-up ankle boots.
MIDDLE THIRD: turn the student in image 2 around 180 degrees to show her directly FROM BEHIND. No face. BACK view hair and ahoge exactly as the back in 3 and 4, single low tied tuft on viewer RIGHT and single fine ahoge curves toward viewer RIGHT. Full draped blue cardigan back naturally falling to just behind waist, ribbed lower edge. Pleated tiered star-embroidered dress back, heels.
RIGHT THIRD: exact TRUE RIGHT PROFILE looking towards page RIGHT like 3 and 4, one blue eye, one visible right gold star earring, one low tied flick of hair behind it. Same dress as 2, show tied shoulder sweater and fine waist ribbon bow, three distinct tiers, Mary Janes.
[dress]
[lock]
[style]
```

## A07 · `assets/wardrobe-casual-details.png`

**定稿检查**　无人物。上排帽衫、麻花开衫、三扣大衣分开平铺。下排围巾、帆布包、两双鞋与星图裙边共四组。可辨织纹、皮革、蕾丝与扣件，纸色一致，边缘完整无字。

**A07a**　`docs/character-design/local/raw-png/book/wardrobe-home-casual.png` → `docs/character-design/local/raw-png/book/wardrobe-winter-and-dress-back.png` → `docs/character-design/local/raw-png/sheets/standard/08-summer-dress.png` → `docs/character-design/local/raw-png/sheets/standard/05-wardrobe-props.png`

```text
Use case: stylized-concept. A new costume designer flat lay, wide 3:2 landscape. Extract the exact GARMENTS and accessories from references 1-3 into an isolated object sheet matching the drawing style of #4. No figures, bodies, faces, mannequin, captions, icons or swatch strip. Evenly spaced two rows on warm off-white #FAF6F0.
Top row 3 separate unfolded front garments: LEFT the calm dusty teal hooded pullover with light drawcords and kangaroo pocket from 1, MIDDLE warm ivory cable knit cardigan with brown buttons from 1, RIGHT dark smoky blue wool hooded duffle coat with three horn toggle closures, cuff tabs, two flap pockets from 2. No scarf on the coat.
Bottom row four groups left to right: warm brown plaid fringed scarf; brown flap canvas cross-body bag with its long shoulder strap in a loop; one pair of pale blue-grey house slippers grouped with a pair of lace-up brown ankle boots; one enlarged curved sample of the ivory summer dress hem with narrow mist blue #9EB3C8 piping, delicate blue-grey and antique gold embroidered star constellations and small scalloped eyelet lace exactly from #3. Neat silhouettes like #4, visible texture differences of cable knit, wool, canvas, suede and cotton. Keep small paper margins at outer edges, everything separated and uncropped, no text.
[style]
```

## A08 · `assets/everyday-carry-props.png`

**定稿检查**　两排各四组。地图与银杏、书与小票、泳卡、掌机和耳机、去冰奶茶、三棱镜及文具、红光手电与系绳镜盖、里脊饭与筷子齐备。纸底细线，物件完整，杯中无冰块。卡面以图形识别，无文字。

**A08a**　`docs/character-design/local/raw-png/sheets/standard/05-wardrobe-props.png` → `docs/character-design/local/raw-png/book/wardrobe-casual-details.png` → `docs/character-design/local/raw-png/book/wardrobe-home-casual.png`

```text
Use case: stylized-concept. New wide 3:2 landscape prop flat lay of exactly EIGHT separate groups in an orderly grid of 4 columns x 2 rows, no drawn grid or markings. Warm ivory paper Japanese anime setting art like style of 1 and 2. #3 for matching purple console color. No people or clothes. Balanced, distinct, visually separated. Slight individual angles, light contact shadows. Read left to right:
TOP ROW: 1 partly folded cream paper campus map with a tiny hand sketched faculty building, route and a drawing of a golden ginkgo leaf; 2 thick blue-grey cloth astronomy textbook with a simple fine line orbital diagram on cover and one narrow cream library checkout slip bookmark; 3 blue swimming pass, only small swimmer pictogram and waves on it, in a clear sleeve; 4 handheld plum-purple games console with black screen, tiny golden Saturn sticker and white wired earbuds coiled by its side.
BOTTOM ROW: 5 clear takeaway cup of caramel brown milk tea with straw and ONE little tilted gold star sticker; 6 transparent triangular glass optics prism refracting a little rainbow alongside a wood pencil and small eraser; 7 small dark astronomy flashlight with a glowing dim RED lens alongside a flat round black telescope lens cap with a thin tether; 8 small ceramic bowl of steaming rice topped with glossy sweet and sour fried pork strips in reddish orange sauce, a pair of wooden chopsticks. Absolutely NO writing, numbers, watermarks or labels on any object or background, no logos. Keep all items fully inside the paper.
[style]
```

**A08b**　前一轮 A08a

```text
Use case: precise-object-edit. Preserve this beautiful landscape 3:2 two-row prop layout exactly, correct only two small points in the lower left. The milk tea should have NO ice cubes at all. Smooth ice-free caramel milk tea with pearls at the bottom, straw through center, slightly tilted one gold star on the cup. Second: make the transparent prism a genuine triangular prism with TWO parallel triangular faces connected by rectangular glass sides, lying on its side like a short Toblerone shape, same little spectral rainbow. Keep the exact other six groups, pencil, eraser, book, map, card, console and white wired earbuds, red flashlight, tethered lens cap, pork rice and chopsticks absolutely unchanged. No text or people.
[style]
```

## A09 · `assets/xiaohei-cat-sheet.png`

**定稿检查**　五态依次为揣爪、趴键盘、侧头等冻干、团睡和竖尾伸展。黑顶有白鼻梁，脸颊、胸和爪留白，背部大块墨色。各姿独立，肢体、耳尾自然，键盘与冻干盘完整，纸面无标题。

**A09a**　`docs/character-design/local/raw-png/book/everyday-carry-props.png` → `docs/character-design/local/raw-png/sheets/standard/04-head-details.png`

```text
Use case: stylized-concept. A beautifully appealing Japanese animation animal model sheet on 3:2 landscape warm ivory. References 1 & 2 for fine warm linework, muted flat cel palette and delicate print texture ONLY. Draw ONLY one original adult black and white cow-pattern tuxedo domestic cat Xiaohei shown in exactly FIVE different complete poses, NO people or human clothing. A rounded short-haired cat with big round olive-golden eyes, tiny pink nose, black ears and ink black crown with a central white blaze, broad black patches on back, black tail, clean snow-white cheeks, chest, belly and four white paws. Identical markings throughout. No collar. Expressive but anatomically natural.
Five isolated, well separated vignettes: top left (1) front loaf pose sitting upright with both neat white front paws tucked together under chest; top middle (2) drowsing sprawled over a computer keyboard, eyes closed and limbs relaxed; top right (3) alert and tilting head sideways to look right into camera hoping for a little freeze dried snack placed beside the cat. Lower left (4) curled up asleep in a round ball with tail around nose; lower right (5) entire SIDE silhouette doing a long luxurious stretch with forelegs out forward, eyes closed, hindquarters up, tail pointing straight up. Ensure all ears and tails clear of edges and neighboring poses. No drawings beyond those 5. No words, letters, borders or captions.
[style]
```

## A10 · `assets/scene-dorm-desk.png`

**定稿检查**　无人宿舍。上床下桌、白枕深蓝被、星图挂布、邻铺和窗外蓝光位置清晰。黄铜灯熄着，灯侧手电、土星本、电脑、耳机、教材、猫照及地上纸箱全部可辨。水彩细线，无乱码。

**A10a**　`docs/character-design/local/raw-png/book/xiaohei-cat-sheet.png` → `docs/character-design/local/raw-png/book/back-cover-vignette.png` → `docs/character-design/local/raw-png/book/lighting-color-script.png` → `docs/character-design/local/raw-png/book/everyday-carry-props.png`

```text
Use case: illustration-story. Create one wide 3:2 detailed hand-drawn Japanese animation background painting for the same character design book. An unoccupied corner of a four-person college dorm at early dusk. No humans, no live animals, no words or legible writing. Single atmospheric interior establishing shot. Pull back to show the entire loft bunk bed with a study desk directly underneath, part of a neighboring bunk receding, a safe ladder, floor and blue window light. Upstairs on the loft: indigo navy quilt slightly rumpled, soft white pillow and hanging navy celestial chart tapestry, wood rail. Lower desk with old brass desk lamp slightly askew, switched off, small portable flashlight standing beside its base; the open dark navy hardcover Saturn observation notebook as in 2, pencil on pages, laptop with dim sky on screen, over-ear headphones, physics and astronomy coursebooks with simple symbols. On a corkboard next to the desk one small pinned white-border instant photograph of the exact black and white tuxedo cat from 1 (ONLY depicted on the photo). A half-unpacked corrugated moving carton on the floor beside bed, flaps folded partly down so it can serve as a makeshift nightstand, one book on top. Quiet evening blue through window, tiny warm squares of far campus buildings, warm wood and cool blue shadows. Use 3 only as lighting/brushwork reference, 4 for objects. Natural perspective, cozy lived-in detail with areas of rest, fine warm brown linework, soft translucent watercolor washes, delicate matte paper grain. Full bleed, no panels, no lettering, no collage, no pixel art. No character.
```

## A11 · `assets/scene-astro-rooftop.png`

**定稿检查**　无人天台。道布森白色摇箱底座、侧目镜、星图木箱、折凳和栏杆彼此分开。树影、暖窗、远处圆顶和暮空三颗排星呼应封面。保留纸面水彩与长影，无字无框，星位作画意示意。

**A11a**　`docs/character-design/local/raw-png/book/cover-art.png` → `docs/character-design/local/raw-png/book/scene-dorm-desk.png` → `docs/character-design/local/raw-png/book/lighting-color-script.png`

```text
Use case: illustration-story. Paint ONE new full bleed 3:2 landscape establishing background for an exquisite Japanese anime setting book. The SAME rooftop as image 1 but wider and completely EMPTY of people. Use its white Dobsonian reflector telescope (long pale cylindrical tube, small side eyepiece near top, sturdy white wooden rocker box and circular ground board, no tripod). Hero telescope near rail to right of center, pointing up and to right. Beside telescope a little open wooden crate of rolled star charts with some pale blue chart tubes poking out, and a small folding canvas stool. Natural perspective lines on rooftop terrace catching the last of the light and long shadows. Railings beyond. Deep dusk campus tree silhouettes and warm lit windows in distant academic buildings, small white observatory dome on left skyline matching the dorm window in reference 2. Sky across upper half of canvas inclines from deep indigo at top through dusty lavender and peach clouds to glowing apricot orange on the horizon. First few bright stars of Orion emerging, including three small aligned belt stars overhead, no graphic connecting lines. As in #2 & #3 background art, delicate detailed warm-brown ink and translucent watercolor on very finely grained matte paper. Evocative, hushed. No people, animals, letters, text, collage, panels or borders. Not pixel art.
```

## Q 版校准前的测点

下表记录初版 P10、P27、P28 所用图版，量法与 R06、R07 相同。精修版改用 [R08–R10 的定稿](reference.md#成书用校准图)，以右耳后单侧低扎发、呆毛弧向、暖棕细线与 2.8 头身为共同基准。

| 图册原稿 | 颅顶 / 下巴 / 鞋底（px） | 头身比 |
| --- | --- | --- |
| chibi/01 挥手 | 31 / 433 / 1241 | 3.010 |
| chibi/02 正面 | 119 / 390 / 965 | 3.122 |
| chibi/02 右侧 | 119 / 390 / 963 | 3.114 |
| chibi/02 背面（下巴估测） | 119 / 390 / 962 | 3.111 |
| chibi/02 斜视 | 119 / 390 / 966 | 3.125 |
| chibi/07 校园 | 87 / 369 / 980 | 3.167 |
| chibi/07 卷袖 | 87 / 369 / 981 | 3.170 |
| chibi/07 夜观 | 87 / 369 / 983 | 3.177 |

## 图版套准

- P10 取新版四视图正面。颅顶和鞋底在原稿的 y = 204、919，金色虚线落在 y = 459.36，下巴落在 y = 459。两者相差 0.36 px。
- P17 正面取 S08，颅顶与鞋底为 62 / 1496 px。背面与右侧取 A06，分别为 62 / 987、64 / 985 px。三列按各自颅顶到鞋底的高度等比缩放，放进 786 × 1460 px 的画框，统一去掉水平辅助线。150 dpi 校样中三列颅顶都在第 413 行，鞋底都在第 998 行，坐标从零起算。
- P27 四视角鞋底均在校样第 1464 行。P28 下排按人物净高排版，三套校园换装与星图裙鞋底均在第 1300 行。
- 书用副本只在与边缘相连的浅纸色上渐变到 `#FAF6F0`。PDF 对 JPEG 编码后的纸白做单色蒙版。封面、四光位、宿舍和天台场景、观测站像素图、模型头像和桌宠均保留各自背景。
- P31 桌宠图集为 1536 × 1872 px，8 列 9 行，每格 192 × 208 px。印刷版保留透明通道。

## 成书验收

精修版 PDF 共 32 页，纸面与裁切框均为 210 × 297 mm。文件从 74,737,966 字节减至 19,529,647 字节，缩小 73.87%。`pdfimages -list` 检出 45 张 JPEG 图版和一张带透明蒙版的精灵图，按版面尺寸计算的嵌入采样密度为 255–295 ppi。`pdffonts` 列出的字体均已嵌入。

印刷版与阅读器共用 32 个书页和 5 套模板。Chrome 分别检查原尺寸图版与印刷副本，每套 46 张图，加载失败、比例误差达到 1% 和页面越界均为 0。两套图的最大纵横比误差分别为 0.01453% 和 0.00748%。PDF 目录的 7 个入口与 8 个书签均指向正确页。阅读器在 1418 px 与 390 px 视口各走完 17 个对开位置和 32 个单页，复核方向键、32 个目录跳转及 46 张图的放大和关闭。

用 `pdftoppm -png -r 150` 渲染全书，先看两张 4 × 4 总览，再用 `view_image` 每批四页逐页查看原尺寸 PNG。末轮调整 P07 说明与 P26 天台图标后，重编并再次导出全部 32 页，复查总览和两张变化页。其余 30 页解码像素一致。以下逐页记录涵盖纸边、断行、图像完整性及双面页序。

| 页 | 图文核对结果 |
| --- | --- |
| 01 | 刊号用细金字排在副标题下，星点避开字母，呆毛、衣摆和望远镜完整。 |
| 02 | 静物居中，观测本、星坠与银杏叶完整，寄语和版本栏分开。 |
| 03 | 七个板块的起止页与章首对应，十色色条和导引星标清晰。 |
| 04 | 主立绘四周与页纸同色，三句原话、档案与人物轮廓分开。 |
| 05 | 土星线徽、档案表、认人线索和页末的耳饰短句分区清晰。 |
| 06 | 四段性格说明成对排列，闲聊与办事两栏留有行距。 |
| 07 | 外圈周四买奶茶，内圈周六玩掌机。五个早八闹钟、周日图书馆及时间浮动齐全。 |
| 08 | 六件未完事项与七段经历并列，喜好栏与上表分隔。 |
| 09 | 四视角完整。背面发束移到画右，四颗棕扣及裙长有注解。 |
| 10 | 两条金色虚线均贴合下巴，颏、肩标注可区分。两幅正面图与六组手足图四周纸色一致。 |
| 11 | 三向头部、虹膜及耳后发圈特写清晰，五项编号及 10 mm 标注齐全。 |
| 12 | 九格表情和图外留白同色，九段台词按图序排列，长句分行清楚。 |
| 13 | 四个动作的书、手、铅笔、木凳与鞋底均在画面内。 |
| 14 | 十色均有 Hex、RGB 和质感说明，四光位对应，六项作画提示完整。 |
| 15 | 基础服装、领结和鞋袜平铺清楚，三栏穿着说明齐全。 |
| 16 | 三套变体站姿可比，帽绳、翻盖袋、卷袖细节可辨。 |
| 17 | 正、背、右三列颅顶与鞋底对齐，纸色连续，肩搭开衫、腰带与星绣完整。 |
| 18 | 三套日常装站姿齐全，睡衣态保留星坠，掌机与帆布包可辨。 |
| 19 | 冬装全身与右侧平铺图之间纸色连续，三件上装、四组配件和三色旁注齐全。 |
| 20 | 八套衣装逐行可读，卷袖装与星图裙的出处分开，页末帽衫和围巾两句完整。 |
| 21 | 八组物件按从左至右、从上到下顺序编号，八条注记各占一行。 |
| 22 | A5 本封面与内页并列，土星环、M42 淡痕与手写记录空栏分开。 |
| 23 | 小黑五种姿态、键盘、冻干与连拍故事齐全。 |
| 24 | 书桌、台灯、手电、相片、纸箱及上铺完整，平面图方向与主画面一致。 |
| 25 | 天台三颗排星、道布森、木箱与折凳清楚，四十分钟回忆与晴阴动线齐全。 |
| 26 | 七处地标都有线绘图标，蓝线和金色虚线绕开名称。线上、校园和家里三组共六个关系节点。 |
| 27 | 挥手立绘与四视角同一造型，背面发束和呆毛转向画右，图注讲解动作和方向。 |
| 28 | 上排九种表情和四种动作，下排三套换装与星图裙等高，四幅图底色衔接自然。 |
| 29 | 四套模型头像、中文名和版本名逐列对应。九表情、十五动作、参数表与三端说明完整。 |
| 30 | 十景台词按观测站顺序排列。里斯本明信片保留日期、标题和一段写生导语。 |
| 31 | 精灵逐行对准说明，帧数为 6、8、8、4、5、8、6、6、6，合计 57。 |
| 32 | 靛底金线徽与封面呼应，结语及装饰条码均在安全区。 |

本轮完成屏幕校样。部分原画在大幅排版时需等比插值，细节上限取决于原稿。封面按 A4 满版计算的原生分辨率约为 124 ppi。纸面色差、纸张透印和装订手感需以实物打样为准。
