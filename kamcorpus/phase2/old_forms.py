"""Modern Turkish word -> attested older written form: a curated table for historical search.

`timeline.diachronic_variants()` rebuilds most older spellings by sound law. This table holds the pairs worth
stating outright, each read against a record in Kam's own corpus (last column). It only widens a search: a row says
"look under this spelling too", never "this word comes from that one".

Row:  modern word | old form | written verb forms | gloss | pattern id | evidence record
  - An old form ending in `-` is a verb stem. The stem itself is never searched (too short, too ambiguous); the
    written forms in the next column are.
  - `!` after a form: search it as a whole word only. A prefix search would catch unrelated modern words
    (tedi* -> tedirgin, sarıg* -> sarığı). The index also folds ñ/n: katun*
    would bring katuñda "in thy presence".
  - pattern id: the entry in corpus/derived/turkish_etymology_patterns.json that explains the change, or `-`.

Left out on purpose. The search index folds ö/o, ü/u, ş/s, ç/c and ı/i, so an old form was dropped when more than
about 2% of its hits are a different word: ulug (ülüg "share"), kudug (küdüg "work"), ölüg (oluğ "gutter"),
tügün (tuğun), üçün (ucun), kadaş (the tail of a hyphenated arkadaş). Forms that are ordinary modern words were
dropped too: köz, tag, alma, eşit, buz, kap. Add a row only with a record that shows the form in that meaning.
"""
from __future__ import annotations

from typing import NamedTuple


class OldForm(NamedTuple):
    modern: str
    old: str                    # a verb stem ends in "-"
    search: tuple[str, ...]     # the written forms that are searched
    gloss: str
    pattern_id: str | None
    record_id: str


_TABLE = """
acı | açıg! | - | bitter | final-g-loss | wilkens:p20c0:178
acun | ajun | - | world | - | dlt_tdk_dizin:dizin:ajun:1
ağaç | ıgaç! | - | tree | initial-y-loss | wilkens:p180c1:8048
ağaç | yıgaç! | - | tree | initial-y-loss | wilkens:p303c1:14138
ağlamak | ıgla- | ıgladı ıglayur ıglamak | weep | initial-y-loss | wilkens:p220c0:10028
ağlamak | yıgla- | yıgladı yıglap yıglayur yıglamak | weep | initial-y-loss | wilkens:p20c0:177
altın | altun | - | gold | labial-disharmony | wilkens:p112c0:4745
anlamak | aŋla- | aŋladı aŋlap aŋlar aŋlamak aŋlamış | understand | old-nasals | wilkens:p71c0:2620
argaç | arkag! | - | weft | - | dlt_tdk_dizin:dizin:arkag:1
aslan | arslan | - | lion | - | wilkens:p376c1:18033
avuç | adut | - | palm of hand | intervocalic-d-to-y | wilkens:p32c0:702
avurt | adurt | - | cheek | intervocalic-d-to-y | clauson_edpt:edpt:p65a:1
ayı | adıg! | - | bear | intervocalic-d-to-y | wilkens:p24c1:402
ayırmak | adır- | adırdı adırtı adırıp adırmak adırmış | separate | intervocalic-d-to-y | wilkens:p208c0:9425
ayrılmak | adrıl- | adrıldı adrıltı adrılıp adrılur adrılmak | part, separate | intervocalic-d-to-y | wilkens:p139c0:6014
azı | azıg! | - | fang | final-g-loss | wilkens:p108c1:4569
bağırsak | bagarsuk | - | intestine | - | wilkens:p919c1:45791
bağırsak | bagırsuk | - | intestine | - | dlt_tdk_dizin:dizin:bagırsuk:1
bağırtlak | bagırlak | - | sandgrouse | - | dlt_tdk_dizin:dizin:bagırlak:1
balta | baltu | - | axe | labial-disharmony | wilkens:p157c0:6899
balta | baldu! | - | axe | labial-disharmony | dlt_tdk_dizin:dizin:baldu:1
batak | batıg! | - | swamp | - | dlt_tdk_dizin:dizin:batıg:1
batur | bagatur | - | hero | - | wilkens:p152c1:6663
bayrak | badruk | - | flag | intervocalic-d-to-y | dts_2016:dict:BADRUQ:1
belli | belgülüg | - | clear, evident | postconsonantal-g-loss | dlt_tdk_dizin:dizin:belgülüg:1
bengi | meŋgü | - | eternal | b-m-alternation | wilkens:p488c1:23970
beniz | meŋiz | - | complexion | b-m-alternation | wilkens:p489c1:24017
bey | beg | - | lord | - | wilkens:p170c0:7567
bıldırcın | budursın | - | quail | - | dlt_tdk_dizin:dizin:budursın:1
bilezik | bilezük | - | bracelet | labial-disharmony | wilkens:p186c1:8344
binmek | min- | minip minüp minmek minmiş | mount | b-m-alternation | wilkens:p491c1:24135
boğaz | boguz | - | throat | labial-disharmony | wilkens:p202c0:9090
boncuk | monçuk | - | bead | b-m-alternation | wilkens:p231c0:10559
boru | borguy | - | trumpet | postconsonantal-g-loss | dlt_tdk_dizin:dizin:borguy:1
boya | bodug | - | dye | intervocalic-d-to-y | wilkens:p201c0:9023
boynuz | müŋüz | - | horn | b-m-alternation | dlt_tdk_dizin:dizin:müñüz müngüz:1
bucak | buçgak | - | corner | postconsonantal-g-loss | wilkens:p211c0:9570
buçuk | bıçuk | - | half | labial-disharmony | dlt_tdk_dizin:dizin:bıçuk:1
budak | butak! | - | branch | - | dlt_tdk_dizin:dizin:butak:1
budun | bodun | - | people | labial-disharmony | clauson_edpt:edpt:p306a:1
bulamak | bulga- | bulgadı bulgamak | stir | postconsonantal-g-loss | clauson_edpt:edpt:p337a:2:ocr
buzağı | buzagu | - | calf | labial-disharmony | wilkens:p214c1:9783
büyük | bedük! | - | big | intervocalic-d-to-y | wilkens:p170c0:7559
büyümek | bedü- | bedüdi bedüp bedür bedümek bedümiş | grow | intervocalic-d-to-y | wilkens:p169c1:7557
cümbüş | cünbiş | - | motion, later revelry | persian-nativised | ktb_ekitap:garib_name:10219
çaput | çapgut | - | rag | postconsonantal-g-loss | dlt_tdk_dizin:dizin:çapgut:1
çekirge | çekürge | - | locust | labial-disharmony | dlt_tdk_dizin:dizin:çekürge:1
çeri | çerig! | - | army | final-g-loss | boeschoten_emt:dict:čärig:1
çevirmek | çevür- | çevürdi çevürüp çevürür çevürmek çevürmiş | turn | labial-disharmony | boeschoten_emt:dict:yüz čäwür=/čävür=:1
çimen | çimgen | - | meadow | postconsonantal-g-loss | wilkens:p248c1:11418
damak | tamgak | - | palate | postconsonantal-g-loss | wilkens:p684c0:34090
darı | tarıg! | - | grain, millet | final-g-loss | wilkens:p693c0:34578
dayı | tagay! | - | maternal uncle | initial-t-to-d | wilkens:p676c0:33703
değil | tegül | - | not | initial-t-to-d | dlt_tdk_dizin:dizin:tegül:1
değil | degül | - | not | initial-t-to-d | yeni_tarama:dilcin1983:p75:e36
demek | te- | tedi! teyür | say | initial-t-to-d | wilkens:p723c0:36050
demir | temür | - | iron | initial-t-to-d | wilkens:p709c1:35434
deniz | teŋiz! | - | sea | old-nasals | wilkens:p711c0:35519
derin | teriŋ | - | deep | old-nasals | wilkens:p316c1:14837
deve | tevey | - | camel | initial-t-to-d | dlt_tdk_dizin:dizin:tevey:1
deve | tewe | - | camel | initial-t-to-d | dlt_tdk_dizin:dizin:tewe:1
dışarı | taşgaru | - | outside | initial-t-to-d | wilkens:p697c1:34801
dinlemek | tıŋla- | tıŋladı tıŋlap tıŋlamak | listen | old-nasals | wilkens:p116c0:4909
diri | tirig | - | alive | final-g-loss | wilkens:p489c0:24001
dirsek | tirsgek | - | elbow | postconsonantal-g-loss | dlt_tdk_dizin:dizin:tirsgek:1
doğmak | tug- | tugar tugmak tugmış | be born, rise | initial-t-to-d | wilkens:p530c0:26105
dokumak | tokı- | tokıdı tokıp tokıyur tokımak tokımış | weave | initial-t-to-d | wilkens:p209c0:9492
dokuz | tokuz | - | nine | initial-t-to-d | wilkens:p165c1:7349
dolamak | tolga- | tolgamak | wind round | postconsonantal-g-loss | clauson_edpt:edpt:p497a:1:ocr
domuz | toŋuz! | - | pig | old-nasals | wilkens:p325c0:15282
donmak | toŋ- | toŋdı toŋmak toŋmış | freeze | old-nasals | wilkens:p747c1:37346
doymak | tod- | todup todmak todmış | be full | intervocalic-d-to-y | wilkens:p740c1:36979
dövmek | tög- | tögmek | beat | g-to-v-labial | boeschoten_emt:dict:tög=:1
durmak | tur- | turur! turmak! turmış | stand | initial-t-to-d | wilkens:p138c0:5968
el | elig! | - | hand | final-g-loss | wilkens:p271c1:12580
elma | almıla | - | apple | - | dlt_tdk_dizin:dizin:almıla:1
erimek | erü- | erümek erümiş | melt | labial-disharmony | wilkens:p137c1:5927
esrimek | esür- | esürmek | be drunk | metathesis-prothesis | wilkens:p141c0:6121
eşek | eşgek | - | donkey | postconsonantal-g-loss | wilkens:p141c0:6133
eşek | eşyek | - | donkey | postconsonantal-g-loss | dlt_tdk_dizin:dizin:eşyék:1
eye | eyegü | - | rib | - | dlt_tdk_dizin:dizin:eyegü:1
geğirmek | kekir- | kekirmek | belch | initial-k-to-g | clauson_edpt:edpt:p712b:4:ocr
gelmek | kel- | keldi! kelip kelür kelir! kelmek kelmiş | come | initial-k-to-g | wilkens:p138c0:5978
gerek | kergek | - | necessary | postconsonantal-g-loss | wilkens:p374c0:17889
geri | kerü! | - | back | initial-k-to-g | wilkens:p383c0:18380
getirmek | keltür- | keltürdi keltürüp keltürür keltürmek | bring | initial-k-to-g | clauson_edpt:edpt:p716b:6:ocr
getirmek | ketür- | ketürdi ketürmek | bring | initial-k-to-g | clauson_edpt:edpt:p706a:1:ocr
gitmek | ket- | ketti! ketdi ketip ketmek! ketmiş! | go | initial-k-to-g | wilkens:p383c1:18405
giymek | ked- | kedmek kedmiş | put on | intervocalic-d-to-y | wilkens:p144c1:6303
göçmek | köç- | köçti köçmek | migrate | initial-k-to-g | wilkens:p415c0:20156
göğüs | kögüz | - | breast | initial-k-to-g | dlt_tdk_dizin:dizin:kögüz:1
gölge | kölige | - | shadow | initial-k-to-g | wilkens:p418c0:20305
gömmek | köm- | kömdi kömüp kömmek | bury | initial-k-to-g | wilkens:p367c0:17526
gönül | köŋül | - | heart, mind | old-nasals | wilkens:p190c0:8458
görmek | kör- | körüp körmek körmiş | see | initial-k-to-g | wilkens:p154c1:6764
gündüz | küntüz | - | daytime | initial-k-to-g | wilkens:p378c0:18114
güvercin | kögürçgün | - | pigeon | g-to-v-labial | wilkens:p415c1:20180
güvercin | kögürçgen | - | pigeon | g-to-v-labial | wilkens:p415c1:20176
güvercin | kökürçkün | - | pigeon | g-to-v-labial | dlt_tdk_dizin:dizin:kökürçkün:1
güvey | küdegü | - | bridegroom | intervocalic-d-to-y | boeschoten_emt:dict:küḏägü:1
güveyi | küdegü | - | bridegroom | intervocalic-d-to-y | wilkens:p453c0:22134
hakan | kagan | - | ruler | - | bitig:oid14:1
hangi | kangı! | - | which | q-to-h | yeni_tarama:dilcin1983:p137:e52
hangi | kayu! | - | which | q-to-h | wilkens:p366c1:17485
hatun | katun! | - | lady | q-to-h | dlt_tdk_dizin:dizin:katun:1
ılgın | yılgun | - | tamarisk | initial-y-loss | yeni_tarama:dilcin1983:p257:e28
ılık | yılıg! | - | lukewarm | initial-y-loss | dlt_tdk_dizin:dizin:yılıg:1
ırak | yırak | - | far | initial-y-loss | wilkens:p916c1:45599
ışık | yaşuk | - | light | initial-y-loss | wilkens:p763c0:38097
içeri | içgerü | - | inside | postconsonantal-g-loss | wilkens:p309c1:14477
için | içün | - | for | labial-disharmony | ktb_ekitap:yusuf_zeliha:248
iğde | yigde | - | oleaster | initial-y-loss | dlt_tdk_dizin:dizin:bar yigde:1
iğne | yigne | - | needle | initial-y-loss | wilkens:p709c0:35412
ikiz | ikkiz | - | twin | - | dlt_tdk_dizin:dizin:ikkiz:1
ileri | ilgerü | - | forward | postconsonantal-g-loss | clauson_edpt:edpt:p144a:5:ocr
iletmek | elt- | eltti! eltdi eltip eltmek eltür | bring, carry | - | wilkens:p272c0:12607
iletmek | ilt- | iltti! iltdi iltip iltüp iltmek iltür | bring, carry | - | wilkens:p321c1:15089
ince | yinçge | - | thin | initial-y-loss | wilkens:p102c1:4262
ince | yinçke | - | thin | initial-y-loss | dlt_tdk_dizin:dizin:yinçke kız:1
inci | yinçü | - | pearl | initial-y-loss | wilkens:p129c1:5565
inek | ingek | - | cow | old-nasals | wilkens:p323c0:15192
ipek | yipek | - | silk | initial-y-loss | boeschoten_emt:dict:yipäk:1
işitmek | eşid- | eşidip eşidüp eşidür eşidmek eşidmiş | hear | - | wilkens:p141c0:6144
iyi | edgü | - | good | intervocalic-d-to-y | wilkens:p104c1:4369
iyi | eyü | - | good | intervocalic-d-to-y | ktb_ekitap:yusuf_zeliha:1258
kadın | katun! | - | lady | - | dlt_tdk_dizin:dizin:katun:1
kamu | kamug | - | all | final-g-loss | dlt_tdk_dizin:dizin:kamug:1
kamu | kamag | - | all | final-g-loss | clauson_edpt:edpt:p627a:4
kapı | kapug | - | door | final-g-loss | dlt_tdk_dizin:dizin:ili kapug:1
kardeş | karındaş | - | sibling | - | dlt_tdk_dizin:dizin:karındaş:1
karınca | karınçak | - | ant | postconsonantal-g-loss | dlt_tdk_dizin:dizin:karınçak:1
kasırga | kasırku | - | whirlwind | - | dlt_tdk_dizin:dizin:kasırku:1
kaşık | kaşuk | - | spoon | labial-disharmony | wilkens:p358c1:17082
katı | katıg! | - | hard | final-g-loss | wilkens:p172c0:7673
kavga | gavga | - | fight | persian-nativised | boeschoten_emt:dict:ġavġā:1
kavun | kagun | - | melon | g-to-v-labial | wilkens:p335c1:15860
kavurmak | kagur- | kagurmak | roast | g-to-v-labial | wilkens:p335c1:15862
kaygı | kadgu | - | sorrow | intervocalic-d-to-y | wilkens:p334c0:15785
kayık | kayguk | - | boat | postconsonantal-g-loss | dlt_tdk_dizin:dizin:kayguk:1
kazanmak | kazgan- | kazganıp kazganur kazganmak kazganmış | earn | postconsonantal-g-loss | wilkens:p213c0:9692
kazık | kazguk | - | stake | postconsonantal-g-loss | clauson_edpt:edpt:p682a:1:ocr
keçi | eçkü | - | goat | metathesis-prothesis | wilkens:p111c1:4712
keçi | eçki! | - | goat | metathesis-prothesis | gronbech_cc:kuman_lehcesi_1992:p69:e479
kelebek | kepeli | - | butterfly | - | dts_2016:dict:KEPÄLI:1
kendi | kentü! | - | self | labial-disharmony | wilkens:p372c1:17811
kendi | kendü | - | self | labial-disharmony | boeschoten_emt:dict:kändü:1
kırlangıç | karlıgaç | - | swallow | - | wilkens:p354c1:16880
kırlangıç | kargılaç | - | swallow | - | dlt_tdk_dizin:dizin:kargılaç:1
kısa | kısga | - | short | postconsonantal-g-loss | wilkens:p135c1:5853
kışla | kışlag | - | winter quarters | final-g-loss | wilkens:p391c0:18786
kıyı | kıdıg! | - | shore, edge | intervocalic-d-to-y | wilkens:p129c1:5576
koç | koçkar | - | ram | - | boeschoten_emt:dict:qočqar:1
koç | koçuŋar | - | ram | - | wilkens:p132c0:5707
komşu | koşnı! | - | neighbour | metathesis-prothesis | dlt_tdk_dizin:dizin:koşnı:1
koymak | kod- | kodup kodmak kodmış koddı | put | intervocalic-d-to-y | wilkens:p404c0:19550
köprü | köprüg | - | bridge | final-g-loss | wilkens:p175c0:7807
kulak | kulkak | - | ear | postconsonantal-g-loss | wilkens:p437c0:21289
kursak | kurugsak | - | crop, stomach | postconsonantal-g-loss | dlt_tdk_dizin:dizin:kurugsak:1
kuru | kurug! | - | dry | final-g-loss | wilkens:p247c0:11338
kurumak | kurı- | kurıdı kurıp kurımak kurımış | become dry | labial-disharmony | wilkens:p441c0:21520
kuşanmak | kurşan- | kurşandı kurşanmak | gird on | - | wilkens:p441c1:21548
kuyruk | kudruk | - | tail | intervocalic-d-to-y | wilkens:p435c0:21160
küçük | kiçig | - | small | labial-disharmony | wilkens:p103c1:4320
niçin | neçün | - | why | - | yeni_tarama:dilcin1983:p170:e10
okumak | okı- | okıdı okıp okır! okımak okımış | call, read | labial-disharmony | wilkens:p123c1:5273
olmak | bol- | boldı! boltı! bolur! bolmak! bolmış | become | - | wilkens:p104c0:4339
orak | orgak | - | sickle | postconsonantal-g-loss | wilkens:p350c0:16620
oturmak | oltur- | olturmak olturup | sit | - | wilkens:p522c1:25721
ödemek | öte- | ötedi! ötemek ötemiş | pay, carry out | - | wilkens:p559c0:27592
ödünç | ötünç! | - | loan | - | dlt_tdk_dizin:dizin:ötünç:1
övmek | ög- | ögdi ögmek ögmiş | praise | g-to-v-labial | wilkens:p101c1:4208
saksağan | sagızgan | - | magpie | - | wilkens:p589c1:29159
sarı | sarıg! | - | yellow | final-g-loss | wilkens:p393c1:18938
sarımsak | sarmusak | - | garlic | metathesis-prothesis | dlt_tdk_dizin:dizin:sarmusak:1
sarımsak | samursak | - | garlic | metathesis-prothesis | dlt_tdk_dizin:dizin:samursak:1
savurmak | sawur- | sawurmak | scatter | postvocalic-b-to-v | boeschoten_emt:dict:sawur=:1
sevmek | sew- | sewmek | love | postvocalic-b-to-v | boeschoten_emt:dict:säw=:1
sıçan | sıçgan | - | mouse | postconsonantal-g-loss | wilkens:p350c1:16676
sırça | sırıçga | - | glass | postconsonantal-g-loss | dlt_tdk_dizin:dizin:sırıçga:1
sıyırmak | sıdır- | sıdırıp sıdırmak | strip off | intervocalic-d-to-y | wilkens:p621c1:30771
sinek | siŋek | - | fly | old-nasals | wilkens:p631c1:31298
sivri | süvri | - | sharp | labial-disharmony | wilkens:p655c0:32614
soğuk | sogık | - | cold | g-to-v-labial | wilkens:p634c1:31500
soğumak | sogı- | sogıp sogımak | cool down | labial-disharmony | wilkens:p634c1:31499
sokmak | suk- | sukmak sukmış | thrust in | labial-disharmony | clauson_edpt:edpt:p805a:4:ocr
sonra | soŋra | - | after | old-nasals | gronbech_cc:kuman_lehcesi_1992:p176:e1592
söylemek | sözle- | sözledi sözlep sözleyür sözlemek sözlemiş | say | - | wilkens:p149c1:6504
su | suw | - | water | postvocalic-b-to-v | dlt_tdk_dizin:dizin:erküz suw:1
susak | susgak | - | dipper | postconsonantal-g-loss | dlt_tdk_dizin:dizin:susgak:1
sülün | süglin | - | pheasant | - | wilkens:p652c1:32456
sürü | sürüg! | - | herd | final-g-loss | wilkens:p654c1:32566
şimdi | imdi! | - | now | - | dlt_tdk_dizin:dizin:imdi:1
şimdi | amtı! | - | now | - | wilkens:p62c0:2134
tanrı | teŋri! | - | god | old-nasals | wilkens:p266c0:12280
tarak | targak | - | comb | postconsonantal-g-loss | dlt_tdk_dizin:dizin:targak:1
tatlı | tatıglıg | - | sweet | final-g-loss | wilkens:p644c1:32013
tatlı | tatlıg | - | sweet | final-g-loss | dlt_tdk_dizin:dizin:tatlıg:1
tavuk | takagu | - | hen | - | dlt_tdk_dizin:dizin:takagu:1
tavuk | takıgu | - | hen | - | wilkens:p681c0:33941
tırmalamak | tarma- | tarmadı tarmamak | scratch | - | wilkens:p489c1:24018
tırnak | tırŋak | - | nail | old-nasals | wilkens:p732c0:36462
tilki | tilkü | - | fox | labial-disharmony | wilkens:p278c0:12882
törpü | törpigü | - | rasp | postconsonantal-g-loss | boeschoten_emt:dict:törpigü:1
tuğra | tugrag | - | ruler's sign | final-g-loss | dlt_tdk_dizin:dizin:tugrag:1
türlü | törlüg! | - | of a kind | final-g-loss | wilkens:p119c1:5086
ufak | uvak! | - | small | - | yeni_tarama:dilcin1983:p234:e27
unutmak | unıt- | unıttı unıtdı unıtıp unıtur! unıtmak unıtmış | forget | labial-disharmony | wilkens:p816c0:40582
utanmak | uvtan- | uvtanur uvtanmak | be ashamed | postvocalic-b-to-v | wilkens:p825c1:41042
uyandırmak | odgur- | odgurtı odgurup odgurmak | wake someone | intervocalic-d-to-y | wilkens:p517c1:25427.1
uyluk | udluk | - | thigh | intervocalic-d-to-y | wilkens:p802c0:39999
uyumak | udı- | udıdı udımak udımış | sleep | intervocalic-d-to-y | wilkens:p274c0:12697
uyuz | uduz | - | scab, itch | intervocalic-d-to-y | wilkens:p802c1:40032
üşümek | üşi- | üşidi üşimek üşimiş | be cold | labial-disharmony | wilkens:p846c1:42026
üvey | ögey! | - | step- | g-to-v-labial | wilkens:p541c0:26649
üzengi | üzeŋü | - | stirrup | old-nasals | boeschoten_emt:dict:üzängü:1
varmak | bar- | barıp barur barmış | go, reach | initial-b-to-v | wilkens:p138c0:5977
vermek | ber- | berdi! berip berür bermek! bermiş | give | initial-b-to-v | wilkens:p122c1:5226
vurmak | ur- | urup | hit | - | wilkens:p201c0:9027
yağmur | yamgur | - | rain | metathesis-prothesis | dlt_tdk_dizin:dizin:yamgur:1
yağrı | yagır! | - | sore back | metathesis-prothesis | yeni_tarama:dilcin1983:p243:e7
yalamak | yalga- | yalgamak yalgap | lick | postconsonantal-g-loss | clauson_edpt:edpt:p926b:4
yalan | yalgan | - | lie | postconsonantal-g-loss | wilkens:p149c1:6503
yalnız | yalŋuz | - | alone | old-nasals | wilkens:p359c1:17139
yalnız | yalaŋuz | - | alone | old-nasals | wilkens:p36c0:894
yalvarmak | yalbar- | yalbardı yalbarıp yalbarur yalbarmak yalbarmış | beg | postvocalic-b-to-v | wilkens:p460c1:22586
yanak | yaŋak | - | cheek | old-nasals | gronbech_cc:kuman_lehcesi_1992:p226:e2070
yanılmak | yaŋıl- | yaŋıldı yaŋılıp yaŋılup yaŋılmak yaŋılmış | err | old-nasals | wilkens:p605c0:29947
yaprak | yapurgak | - | leaf | - | dlt_tdk_dizin:dizin:yapurgak:1
yaprak | yapırgak | - | leaf | - | wilkens:p243c0:11144
yastık | yastuk | - | pillow | labial-disharmony | dlt_tdk_dizin:dizin:yastuk:1
yavuz | yawuz | - | bad | postvocalic-b-to-v | boeschoten_emt:dict:yawuz:1
yaya | yadag! | - | on foot | intervocalic-d-to-y | wilkens:p867c1:43103
yayla | yaylag | - | summer pasture | final-g-loss | wilkens:p895c1:44560
yazık | yazuk | - | sin | labial-disharmony | clauson_edpt:edpt:p985b:3
yenge | yeŋge | - | brother's wife | old-nasals | wilkens:p898c1:44720
yıldız | yultuz | - | star | labial-disharmony | wilkens:p100c1:4172
yirmi | yigirmi | - | twenty | - | dlt_tdk_dizin:dizin:yigirmi:1
yirmi | yegirmi | - | twenty | - | clauson_edpt:edpt:p915b:3:ocr
yoğurt | yogrut | - | yoghurt | metathesis-prothesis | wilkens:p924c1:46086
yonca | yorınçga | - | clover | postconsonantal-g-loss | wilkens:p930c1:46374
yorgan | yogurkan | - | blanket | postconsonantal-g-loss | dlt_tdk_dizin:dizin:yogurkan:1
yufka | yuvka | - | thin | - | clauson_edpt:edpt:p874a:2
yufka | yupka | - | thin | - | dlt_tdk_dizin:dizin:yupka:1
yukarı | yokaru | - | up | labial-disharmony | wilkens:p125c1:5395
yumak | yumgak | - | ball of thread | postconsonantal-g-loss | wilkens:p935c1:46663
yumruk | yudruk | - | fist | intervocalic-d-to-y | wilkens:p933c1:46541
yumurta | yumurtga | - | egg | postconsonantal-g-loss | wilkens:p155c1:6807
yumuşak | yumşak | - | soft | - | wilkens:p339c1:16063
yürümek | yorı- | yorıdı yorıp yorıyur yorımak yorımış yorır | walk | labial-disharmony | wilkens:p109c0:4591
"""


def _load() -> tuple[tuple[OldForm, ...], frozenset[str]]:
    rows, whole = [], set()
    for line in _TABLE.strip().splitlines():
        modern, old, written, gloss, pattern, record = (x.strip() for x in line.split(" | "))
        search = []
        for form in ([old] if written == "-" else written.split()):
            if form.endswith("!"):
                form = form[:-1]
                whole.add(form)
            search.append(form)
        rows.append(OldForm(modern, old.rstrip("!"), tuple(search), gloss, None if pattern == "-" else pattern, record))
    return tuple(rows), frozenset(whole)


ROWS, WHOLE_WORD_ONLY = _load()

# The forms that the docstring says were left out on purpose, and a pair where the form is nearly always another word
# (bardı "went"). The old-form finder does not search them either.
LEFT_OUT = frozenset("ulug kudug ölüg tügün üçün kadaş köz tag alma eşit buz kap".split())
LEFT_OUT_PAIRS = frozenset({("vermek", "bar-")})

# Irregular pairs for the search alone: modern word | old form | gloss | evidence record. ROWS also feeds the timelines and the
# word pages, where a new form can change the earliest date of a word, so a pair moves there only when someone decides that it
# dates the word.
_SEARCH_ONLY = """
çapak | çalpak | dirt, mud | wilkens:p235c1:10761
evet | yemet | yes | dlt_tdk_dizin:dizin:yemet:1
güve | küye | moth | dlt_tdk_dizin:dizin:küye:1
ile | birle | with | dlt_tdk_dizin:dizin:birle:1
komşu | konşı | neighbour | dlt_tdk_dizin:dizin:konşı:1
kuşak | kurşag | belt | dlt_tdk_dizin:dizin:kurşag:1
pekmez | bekmes | grape syrup | dlt_tdk_dizin:dizin:bekmes:1
sakız | sagız | gum | dlt_tdk_dizin:dizin:sagız:1
şimdi | emdi | now | dlt_tdk_dizin:dizin:emdi:1
turna | turya | crane | wilkens:p777c1:38817
yonca | yorınça | clover | dlt_tdk_dizin:dizin:yorınça:1
"""
SEARCH_ONLY = tuple(OldForm(modern, old, (old,), gloss, None, record) for modern, old, gloss, record in
                    (line.split(" | ") for line in _SEARCH_ONLY.strip().splitlines()))

_BY_MODERN: dict[str, tuple[OldForm, ...]] = {}
for _r in ROWS:
    _BY_MODERN[_r.modern] = _BY_MODERN.get(_r.modern, ()) + (_r,)


def rows_for(word: str) -> tuple[OldForm, ...]:
    """Rows for a modern word given in lower-case Turkish spelling (verbs as infinitives: gelmek)."""
    return _BY_MODERN.get(word, ())


def search_forms(word: str) -> tuple[str, ...]:
    """Old written forms to search for `word`, in table order, without repeats."""
    return tuple(dict.fromkeys(f for r in rows_for(word) for f in r.search))
