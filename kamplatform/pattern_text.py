"""Turkish text for the parts of the pattern study that its file holds in English only: warnings, notes, date notes,
the meanings and wording inside origin chains, and work titles.

Every entry is keyed by the exact English text. When the study changes a sentence, the page shows the new English
sentence, marked as English, until its Turkish is written here; an old translation is never shown for a new text.
"""
from __future__ import annotations

import hashlib
import re

from kamplatform import share

DATE_NOTE = {
    "Composed in 1069–70. It survives only in later copies.": "1069–70’te yazıldı. Elimizde yalnızca daha geç nüshaları var.",
    "Compiled in 1072–77. The form is taken from a modern index to the text.": "1072–77’de derlendi. Biçim, metnin günümüzde hazırlanmış dizininden alındı.",
    "The travels began in 1640. The text was finished by about 1684.": "Geziler 1640’ta başladı, metin 1684 dolaylarında tamamlandı.",
    "Dated by the poet's period. The manuscript was copied in 1545.": "Tarih, şairin yaşadığı döneme dayanıyor. Yazma 1545’te istinsah edildi.",
    "Dated by the poet's lifetime, not by the poem.": "Tarih şiirin değil, şairin yaşadığı yıllardır.",
    "Completed in 1312. The author's copy is lost; the oldest copy is from 1335.": "1312’de tamamlandı. Yazarın nüshası kayıp; en eski nüsha 1335’ten.",
    "1451 is the date of the copy. The text itself is older.": "1451, nüshanın tarihidir. Metnin kendisi daha eskidir.",
    "Composed in 1423–24. The base manuscript was copied in 1544.": "1423–24’te yazıldı. Esas alınan yazma 1544’te istinsah edildi.",
    "Dated by the poet's life. The manuscript is undated, probably 15th century.": "Tarih, şairin yaşamına dayanıyor. Yazma tarihsiz, büyük olasılıkla 15. yüzyıldan.",
    "Dated by the poet's lifetime.": "Tarih, şairin yaşadığı yıllardır.",
    "Dated by the sultan's reign. The text survives in a copy of about 1645.": "Tarih, padişahın saltanat yıllarıdır. Metin, 1645 dolaylarında istinsah edilmiş bir nüshayla günümüze ulaştı.",
    "The first part of the manuscript is dated 1303. Quoted from the 1880 edition.": "Yazmanın ilk bölümü 1303 tarihlidir. Satır 1880 neşrinden aktarıldı.",
    "Dated by the poet's century.": "Tarih, şairin yaşadığı yüzyıldır.",
    "Compiled by December 1549. This part draws on older chronicles.": "Aralık 1549’a dek derlendi. Bu bölüm daha eski vakayinamelere dayanıyor.",
    "The poet's earliest dated poem is from 1544, and the poet was active until about 1600. This poem has no date.": "Şairin tarihi bilinen ilk şiiri 1544’ten; şair 1600 dolaylarına dek yazdı. Bu şiirin tarihi yok.",
    "Composed in 1310. This manuscript was copied in 1697.": "1310’da yazıldı. Bu yazma 1697’de istinsah edildi.",
}

NOTE = {
    "Words in square brackets are the 2020 editor's, not Abū Ḥayyān's.": "Köşeli ayraç içindeki sözler Ebû Hayyân’ın değil, 2020 neşrini hazırlayanındır.",
    "Counter-example: NOT a 15th-century attestation.": "Karşı örnek: 15. yüzyıl tanığı değildir.",
    "Counter-example: NOT a 1908 attestation.": "Karşı örnek: 1908 tanığı değildir.",
    'The first quote means "written"; the later witness means "letter".': "İlk cümlede anlam “yazılmış”, diğer tanıkta “mektup”.",
    'Persian dil "heart" is a homograph.': "Farsça dil “gönül” aynı yazılan başka bir sözcüktür.",
    "Clauson derives the word from Sogdian, Tietze from Persian. Its h- may be old, so this is not a clean case of q- > h-.": "Clauson sözcüğü Soğdcaya, Tietze Farsçaya bağlar. h- eski olabilir; bu yüzden q- > h- değişmesinin kesin bir örneği sayılmaz.",
    "Reverse direction: the y- form is the later one.": "Ters yön: y-’li biçim sonradan ortaya çıkmıştır.",
    "The y- form jibek is listed in the dictionary cited here. It comes from the later, second part of the same manuscript.": "y-’li biçim jibek, burada anılan sözlükte geçer; aynı yazmanın daha geç olan ikinci bölümünden gelir.",
    'Here a verbal noun, "one should love him". The other witness has the noun "love".': "Burada fiilden türemiş ad olarak geçer: “onu sevmek gerek”. Diğer tanıkta ad olarak “sevgi” var.",
    'Causative suwsat- "make thirsty".': "Ettirgen biçim: suwsat- “susatmak”.",
    'The first quote means "as long as God wills"; it is not yet the exclamation.': "İlk cümlede anlam “Tanrı dilediği sürece”; henüz ünlem değil.",
    'Here "leaves, sheets"; "documents" is a later sense.': "Burada “yapraklar”; “belgeler” anlamı sonradan ortaya çıkmıştır.",
    "The 1790 line is a poetic adjective, a century before aeroplanes: form and sense must be dated apart.": "1790’daki dizede şiirsel bir sıfattır, uçaktan bir yüzyıl önce: biçim ile anlam ayrı ayrı tarihlenmeli.",
    'Here "one who stakes his life", not yet "acrobat".': "Burada “canını ortaya koyan”; henüz “akrobat” değil.",
    'Here "sister"; "nurse" is a later sense.': "Burada “kız kardeş”; “hastabakıcı” anlamı sonradan ortaya çıkmıştır.",
    'The first quote has tiryâk "antidote"; the later witness has tiryâkî "addict".': "İlk cümlede tiryâk “panzehir”, diğer tanıkta tiryâkî “bağımlı” geçer.",
    "The ı- replaces an older a-. It is not an added vowel as in iskele.": "ı-, eski bir a-’nın yerini almıştır; iskele’deki gibi sonradan eklenen bir ünlü değildir.",
    "The dictionaries disagree: Tietze gives Byzantine Greek, and the donor entry cited here takes the Greek word from Italian.": "Sözlükler aynı görüşte değil: Tietze Bizans Yunancasını verir; burada anılan kaynak dil maddesi ise Yunanca sözcüğü İtalyancaya bağlar.",
    "Contested; mark as probable at most.": "Tartışmalıdır; en çok “olası” denebilir.",
    "One standard dictionary gives Greek výsino first.": "Temel sözlüklerden biri önce Rumca výsino biçimini verir.",
    'In 1935 the printed French gloss is "indice", not "image": the likeness to image belongs to the later sense.': "1935’te basılı Fransızca karşılık “image” değil, “indice”tir: image ile benzerlik sonraki anlama aittir.",
    "A garbled newspaper scan shows the word already in December 1934.": "Harfleri bozuk okunmuş bir gazete taramasında sözcük daha Aralık 1934’te geçiyor.",
    "The writer is mocking proposed replacements, not adopting the word.": "Yazar önerilen karşılıklarla alay ediyor; sözcüğü benimsemiyor.",
    "The writer is mocking the proposal. The older word is in the Kutadgu Bilig (see the other witness).": "Yazar öneriyle alay ediyor. Eski sözcük Kutadgu Bilig’de geçer (diğer tanığa bakın).",
    "An old word brought back, not a new coinage.": "Yeni türetme değil, geri getirilmiş eski bir sözcük.",
    'Not emir "order" (Arabic amr), which looks the same in modern spelling.': "“Buyruk” anlamındaki emir (Arapça amr) değildir; bugünkü yazımda ikisi aynıdır.",
    "A return through French sirop is possible but not proven.": "Fransızca sirop üzerinden geri dönmüş olabilir, ama kanıtlanmış değil.",
    "Export: see kaikki_donor fr:kiosque, which names Ottoman Turkish.": "Türkçeden çıkış: Fransızca kiosque maddesi Osmanlı Türkçesini kaynak gösterir.",
    'Already "guest" here.': "Burada anlam artık “konuk”.",
    'In this 1451 text the sense is still "help, favour".': "Bu 1451 metninde anlam hâlâ “yardım, lütuf”.",
    "A false hit for the loan; the genuine word is in the Fatih law code.": "Alıntı sözcükle ilgisi yoktur; aranan sözcük Fatih kanunnamesinde geçer.",
    "Evliya on a river name: the people say Hoşaf for Hoşâb. The line proves the sound change, not the food.": "Evliya bir ırmak adını anlatıyor: halk Hoşâb’a Hoşaf diyor. Satır yiyeceği değil, ses değişmesini kanıtlar.",
}
# English wording made plain for readers; the study's own text names an internal file or a label the page does not use
NOTE_EN = {
    "Counter-example: NOT a 15th-century attestation.": "Counter-example: this is not a 15th-century attestation.",
    "Counter-example: NOT a 1908 attestation.": "Counter-example: this is not a 1908 attestation.",
    "Export: see kaikki_donor fr:kiosque, which names Ottoman Turkish.": "Out of Turkish: the entry for French kiosque names Ottoman Turkish as its source.",
    'The first quote means "written"; the later witness means "letter".': 'The first quote means "written"; the other witness means "letter".',
    'The first quote has tiryâk "antidote"; the later witness has tiryâkî "addict".': 'The first quote has tiryâk "antidote"; the other witness has tiryâkî "addict".',
}

PITFALL = {
    'Runiform bar- covers both "exist" and "go"; read the line before deciding which verb it is.': "Runik yazıda bar- hem “var olmak” hem “varmak, gitmek” olabilir; hangisi olduğuna satırı okuyup karar verin.",
    "Initial v- in vakit, vali, vagon is donor v-/w-, unrelated to this change.": "Vakit, vali, vagon sözcüklerindeki v-, kaynak dilden gelen v-/w-’dir; bu değişimle ilgisi yoktur.",
    'dil also spells Persian dil "heart": the earliest "dil" hits in Ottoman verse are usually Persian.': "dil, Farsça dil “gönül” sözcüğünün de yazılışıdır: Osmanlı şiirindeki en eski “dil” eşleşmeleri çoğunlukla Farsçadır.",
    "Ottoman ط may stand for spoken d-, so a t- transcription does not prove a t- pronunciation.": "Osmanlı yazısındaki ط, söyleyişteki d-’yi gösterebilir; bu yüzden t-’li çeviri yazı t- söyleyişini kanıtlamaz.",
    "An editor writing gel- in a 14th-century text is making a phonological judgement, not reading a letter.": "14. yüzyıldan bir metni yayıma hazırlayan gel- yazıyorsa bir harfi okumuş değil, söyleyiş üzerine bir yargıya varmıştır.",
    'kör "blind" is Persian; kör- "see" is the ancestor of gör-.': "kör “görmeyen” Farsçadır; kör- “görmek” ise gör- fiilinin eski biçimidir.",
    'ayak "cup" (Old Turkic ayaq, always with y) is a different word: Kutadgu Bilig ayak is the cup, not the foot.': "ayak “kadeh” (Eski Türkçe ayaq, hep y’li) başka bir sözcüktür: Kutadgu Bilig’deki ayak kadehtir, organ değil.",
    "Not every y is from d: yay, ay, toy have original y.": "Her y, d’den gelmez: yay, ay, toy sözcüklerinde y baştan beri vardır.",
    "The accusative -(ı)g and the adjective suffix -lıg end the same way; check that -g belongs to the stem.": "Belirtme durumu eki -(ı)g ile sıfat eki -lıg da aynı sesle biter; -g’nin köke ait olduğunu denetleyin.",
    'In the phrase ulu yïlqa of a mid-8th-century inscription, ulu is "dragon", a year name borrowed from Chinese. It is not ulu "great" from uluγ.': "8. yüzyıl ortasından bir yazıttaki ulu yïlqa sözünde ulu, Çinceden alınmış bir yıl adıdır: “ejderha”. uluγ’dan gelen ulu “büyük” değildir.",
    "Kipchak and Chagatai keep the g (yalgan, kalgan); a -gan form in a late text may be eastern, not old.": "Kıpçakça ve Çağatayca g’yi korur (yalgan, kalgan); geç bir metindeki -gan’lı biçim eskiliğe değil, Doğu Türkçesine işaret edebilir.",
    'yalaŋ "naked" in the Orkhon texts is not yalan "lie".': "Orhun metinlerindeki yalaŋ “çıplak”, yalan sözcüğü değildir.",
    "ev, sev-, av have v from b, not from g; use the b>v pattern.": "ev, sev-, av sözcüklerindeki v, g’den değil b’den gelir; b > v sürecine bakın.",
    "Ottoman غ and و are clearly different letters, so here the spelling is real evidence.": "Osmanlı yazısında غ ile و açıkça ayrı harflerdir; bu yüzden burada yazım gerçek kanıttır.",
    'Search folding treats n, ñ and ŋ alike, so read the snippet: bana "to me" and bañā look the same in the index.': "Arama n, ñ ve ŋ’yi bir tutar; bu yüzden satırı okuyun: bana ile bañā dizinde aynı görünür.",
    'kanuñ "your blood" is a false hit for kanun "law".': "kanuñ “senin kanın”, kanun “yasa” ile karıştırılmamalıdır.",
    'koyun "bosom" is a separate word.': "koyun “kucak, göğüs” ayrı bir sözcüktür.",
    "The y- in suyu (not *susu) is the trace of the lost consonant.": "suyu biçimindeki y (*susu değil), yitirilen ünsüzün izidir.",
    "Very short strings return noise; always add source_id or a date window.": "Çok kısa diziler ilgisiz sonuç getirir; aramayı bir kaynakla ya da tarih aralığıyla sınırlayın.",
    "Frozen Ottoman spelling with و outlived the spoken vowel, so late rounded spellings are not proof of pronunciation.": "Vav (و) ile kalıplaşmış yazım, söyleyiş değiştikten sonra da sürmüştür; geç tarihli yuvarlak ünlülü yazımlar bu yüzden söyleyişi kanıtlamaz.",
    "Modernised editions silently write altın, değil; check the work's manifest notes.": "Yazımı güncellenmiş yayımlar, belirtmeksizin altın, değil yazar; eserin künye notlarına bakın.",
    "Folding merges ḳ, q and k, and ḫ, ḥ and h: check the diacritic in the snippet.": "Arama ḳ, q, k’yi ve ḫ, ḥ, h’yi bir tutar: satırdaki harf işaretine bakın.",
    "hatun: the ḫ- form already appears in Old Uyghur, and one standard dictionary takes the Turkish word back from Persian.": "hatun: ḫ-’li biçim daha Eski Uygurcada görünür; temel sözlüklerden biri Türkçedeki sözcüğü Farsçadan geri alınmış sayar.",
    "men in an Ottoman text can be a Chagatai or Azerbaijani literary choice, not an archaism.": "Osmanlı metnindeki men eskicil bir biçim değil, Çağatayca ya da Azerbaycan Türkçesi etkisinde edebî bir seçim olabilir.",
    "Do not extend the rule to words without a nasal.": "Kural, içinde geniz ünsüzü bulunmayan sözcüklere uygulanmamalıdır.",
    "Direction differs by word: demand an early dated witness for each.": "Yön sözcükten sözcüğe değişir: her biri için erken tarihli bir tanık arayın.",
    "inci is itself an early Chinese loan; see the Inner Asian pattern.": "inci de Çinceden eski bir alıntıdır; İslam öncesi İpek Yolu sözcükleri sürecine bakın.",
    "Both orders may be equally early: yağmur is already in Old Uyghur, so yamgur is a dialect variant, not automatically the ancestor.": "İki sıralanış da aynı ölçüde eski olabilir: yağmur Eski Uygurcada da vardır; yamgur, ana biçim değil ağız biçimi olabilir.",
    "Prothesis before s+consonant is a separate, Greek and Italian pattern.": "s + ünsüz önünde ünlü türemesi ayrı bir süreçtir; Rumca ve İtalyanca sözcüklerde görülür.",
    "Use the attested Chuvash and Yakut forms only. The Altaic protoforms in comparative databases are contested and are not evidence.": "Yalnızca tanıklanmış Çuvaşça ve Yakutça biçimleri kullanın. Karşılaştırma veri tabanlarındaki Altayca ana biçimler tartışmalıdır, kanıt sayılmaz.",
    "A Chuvash word with z may be a Tatar loan.": "z’li bir Çuvaşça sözcük Tatarcadan alınmış olabilir.",
    'State it as "possibly an old dual"; no Kam source proves the function.': "“Belki eski bir ikil eki” demekle yetinin; Kam’daki hiçbir kaynak bu işlevi kanıtlamıyor.",
    "The date of the base is not the date of the derivative.": "Tabanın tarihi türevin tarihi sayılamaz.",
    '-lI from -lIg and the converb or noun ending in -lI are different. The -lık in balık "fish", a native word, is part of the root.': "-lIg ekinden gelen -lI ile ulaç ya da ad yapan -lI eki birbirinden ayrıdır. Yerli bir sözcük olan balık’taki -lık kökün parçasıdır.",
    "A borrowed base (kitapçı) makes a Turkish word with a foreign root: report both.": "Alıntı bir taban (kitapçı), yabancı köklü bir Türkçe sözcük verir: ikisini de belirtin.",
    'konak "dandruff; millet" is a homograph of konak "stopping place".': "konak “kepek; darı”, konak “konaklama yeri” ile aynı yazılan başka bir sözcüktür.",
    "-ak in tabak, emlak, ahlak is part of a loan.": "tabak, emlak, ahlak sözcüklerindeki -ak alıntının parçasıdır.",
    'Old Turkic bilgi can be bilig + possessive -i ("his knowledge"), not the noun bilgi. In the same way, sewgi in Kutadgu Bilig 4808 is best read as sewüg + -i.': "Eski Türkçe bilgi, bilgi adı değil, bilig + iyelik eki -i (“onun bilgisi”) olabilir. Aynı biçimde Kutadgu Bilig 4808’deki sewgi de en iyi sewüg + -i diye okunur.",
    "Reform dictionaries revived many -gi words with new senses.": "Dil devrimi sözlükleri pek çok -gi’li sözcüğü yeni anlamlarla canlandırdı.",
    'içim in a 1069 text may be iç + possessive -im ("my inside"), not içim "sip".': "1069 tarihli metindeki içim, “yudum” değil, iç + iyelik eki -im (“benim içim”) olabilir.",
    "turunç, birinç and pirinç are Persian loans, not -Inç nouns.": "turunç, birinç, pirinç Farsça alıntılardır; -Inç’lı adlar değildir.",
    "Reform words (olgun aside) such as özgün and etkin use the same ending on new bases.": "özgün, etkin gibi devrim sözcükleri (olgun dışında) aynı eki yeni tabanlara getirir.",
    "anla- and dinle- contain nouns that no longer exist alone; look for them in Old Turkic. söyle- comes from sözle-, built on söz, which is still in use.": "anla- ve dinle- bugün tek başına yaşamayan adlar içerir; onları Eski Türkçede arayın. söyle- ise bugün de kullanılan söz’den türemiş sözle-’den gelir.",
    "Loan bases take -la- freely (hazırla-), so -la- says nothing about origin.": "Alıntı tabanlar da -la- ekini kolayca alır (hazırla-); ek, köken konusunda bir şey söylemez.",
    "Loan adjectives join in (masmavi, bembeyaz): the pattern is Turkish even if the base is Arabic.": "Alıntı sıfatlar da bu kalıba girer (masmavi, bembeyaz): taban Arapça olsa da kalıp Türkçedir.",
    "sarsar- or tıptıp-type words are ideophones, not intensives.": "sarsar-, tıptıp türü sözcükler pekiştirme değil, yansımadır.",
    "Late attestation reflects genre, not birth: high literature avoided these words.": "Geç tanıklanmaları, sonradan doğduklarını değil, metin türünün etkisini gösterir: yüksek edebiyat bu sözcüklerden kaçınırdı.",
    "Do not invent a phrase: at least one witness of the unfused form, or an old dictionary note, is needed.": "Söz öbeği uydurmayın: kaynaşmamış biçimin en az bir tanığı ya da eski bir sözlük notu gerekir.",
    "Folk etymology loves this pattern.": "Halk etimolojisine en çok bu tür sözcüklerde rastlanır.",
    "The 1928 spelling guide created many one-word spellings; the phrase is centuries older.": "Bitişik yazımların çoğunu 1928 imlâ kılavuzu getirdi; söz öbeği yüzyıllarca daha eskidir.",
    "A first date of 1928–1929 for a -p/-t/-ç loan is nearly always a spelling artefact.": "-p/-t/-ç ile biten bir alıntının ilk tarihi 1928–1929 çıkıyorsa, bunun nedeni hemen her zaman yazım değişikliğidir.",
    "Native words also alternate (ağaç, ağacı): alternation is not proof of a loan.": "Yerli sözcüklerde de ünsüz değişir (ağaç, ağacı): değişim, sözcüğün alıntı olduğunu kanıtlamaz.",
    "Native nouns drop vowels too: ağız, ağzı; burun, burnu; oğul, oğlu.": "Yerli adlarda da ünlü düşer: ağız, ağzı; burun, burnu; oğul, oğlu.",
    "Metre often forces the cluster form, so verse cannot date the epenthesis.": "Vezin çoğu kez iki ünsüzü yan yana bırakan biçimi gerektirir; bu yüzden şiir, ünlü türemesini tarihlemeye yaramaz.",
    "European words also have vowels in contact (kooperatif), so a vowel pair alone does not show Arabic origin.": "Avrupa dillerinden gelen sözcüklerde de yan yana ünlü bulunur (kooperatif); ünlü çifti tek başına Arapça kökeni göstermez.",
    'sıhhat and saat fell together in dialects: "saat" may mean health in saatler olsun.': "sıhhat ile saat ağızlarda birleşti: saatler olsun sözündeki “saat”, sağlık anlamında olabilir.",
    "Date the borrowing and the shift to singular separately.": "Alıntılanmayı ve tekil anlama geçişi ayrı ayrı tarihleyin.",
    "Old texts normally keep the plural sense; do not read a modern singular into them.": "Eski metinler genellikle çoğul anlamı korur; bugünkü tekil anlamı onlara yüklemeyin.",
    "CaCiC also fits a few native and European words (hani, katil homographs).": "CaCiC kalıbına Türkçe ve Batı dillerinden gelme birkaç sözcük de uyar (hani; aynı yazılan katil sözcükleri).",
    "müzik, müjde and mürdüm start with mü- but are not mu- participles.": "müzik, müjde ve mürdüm mü- ile başlar, ama mu-’lu sıfat-fiil değildir.",
    'inkılap in 1390 is "turning", not "revolution"; istiklal is not yet "independence".': "1390’daki inkılap “devrim” değil, “dönme”dir; istiklal de henüz “bağımsızlık” değildir.",
    "isti- also starts Italian and Greek words with a prothetic vowel (istif, istiridye).": "isti-, başına ünlü eklenmiş İtalyanca ve Rumca sözcüklerde de bulunur (istif, istiridye).",
    "French -ate/-at words (sonat, plaket) share the ending.": "Fransızca -ate/-at’lı sözcükler de (sonat, plaket) aynı sesle biter.",
    "Not every -et is Arabic: evet, sepet and bilet are not.": "Her -et Arapça değildir: evet, sepet, bilet değildir.",
    "The fused spelling is a matter of orthography: date the phrase.": "Bitişik yazılması bir imlâ konusudur: söz öbeğini tarihleyin.",
    'Say "coined in Ottoman" only when the Arabic sense is absent or later.': "“Osmanlı Türkçesinde türetildi” demek için bu anlamın Arapçada bulunmaması ya da daha geç olması gerekir.",
    "The form may be old with another meaning: tayyare is an adjective in 1790 verse; meşrutiyet has a legal sense in a 1672 court register.": "Biçim başka bir anlamla eski olabilir: tayyare 1790’daki bir dizede sıfattır; meşrutiyet 1672 tarihli bir sicilde hukuk terimidir.",
    'If Persian lacks the whole compound, the origin is "formed in Ottoman from Persian parts".': "Bileşiğin bütünü Farsçada yoksa köken “Farsça ögelerle Osmanlı Türkçesinde kuruldu” olur.",
    "hastane in a 15th-century divan volume is the editor's own prose.": "15. yüzyıldan bir divanın yayımında geçen hastane, yayıma hazırlayanın kendi cümlesindendir.",
    "Turkish bir- words (biraz, birkaç) are not bi- compounds.": "Türkçe bir-’li sözcükler (biraz, birkaç) bi-’li bileşik değildir.",
    "Arabic na- words (nasip, namus) have na- in the root.": "Arapça na-’lı sözcüklerde (nasip, namus) na- kökün parçasıdır.",
    "Phonological nativeness proves nothing: çarşı and hafta obey Turkish sound rules.": "Bir sözcüğün Türkçenin ses yapısına uyması yerli olduğunu kanıtlamaz: çarşı ve hafta Türkçenin ses kurallarına uyar.",
    'Folk etymologies (çarşı from "dört yan karşı") are common; ask for the Persian form.': "Halk etimolojileri (çarşı için “dört yan karşı”) yaygındır; Farsça biçimini arayın.",
    "Do not name the ultimate source as the origin of the Turkish word.": "İlk kaynağı Türkçe sözcüğün kökeni diye göstermeyin.",
    'If Arabic and Persian forms are the same, say "Arabic or Persian" instead of choosing.': "Arapça ve Farsça biçimler aynıysa seçim yapmayın; “Arapça ya da Farsça” deyin.",
    "Arabic isti-, ispat, iskân look alike: test for an Arabic root first.": "Arapça isti-, ispat, iskân benzer görünür: önce Arapça kök olup olmadığını sınayın.",
    "Italian scala and Greek skala are both possible; the date and the vowel e decide, and often the answer stays open.": "İtalyanca scala da Rumca skala da olabilir; tarih ve e ünlüsü belirler, çoğu kez de yanıt açık kalır.",
    "Greek may itself have the word from Italian (palanga, fortuna); state the last step only if a source supports it.": "Rumca da sözcüğü İtalyancadan almış olabilir (palanga, fortuna); son adımı ancak bir kaynak destekliyorsa belirtin.",
    "-os in kaos and lotos is learned French or Latin.": "kaos ve lotos sözcüklerindeki -os, Fransızca ya da Latinceden gelen kitabî biçimdir.",
    "Some plant names came through Arabic (kiraz may be Arabic karaz from Greek); two standard works may disagree.": "Kimi bitki adları Arapça üzerinden geldi (kiraz, Rumcadan alınmış Arapça karaz olabilir); iki temel eser farklı görüşte olabilir.",
    "Village and family names (Kiraz, Fındıklı) are not attestations of the noun.": "Köy ve aile adları (Kiraz, Fındıklı) adın tanığı sayılmaz.",
    'kanuñ "your blood" gives false early hits for kanun.': "kanuñ “senin kanın”, kanun aranırken yanıltıcı erken sonuçlar verir.",
    "Direct Greek loans (kandil may be one) and Arabic-mediated ones can be identical; check vowels and spelling with ق.": "Doğrudan Rumcadan gelenlerle (kandil bunlardan olabilir) Arapça üzerinden gelenler aynı görünebilir; ünlülere ve ق’lı yazıma bakın.",
    "Older sea words such as kadırga are Greek, not Italian.": "kadırga gibi daha eski denizcilik sözcükleri İtalyanca değil, Rumcadır.",
    "Venetian forms explain vowels better than standard Italian (marangoz < marangon).": "Venedikçe biçimler ünlüleri ölçünlü İtalyancadan daha iyi açıklar (marangoz < marangon).",
    "French replaced some Italian forms later (politika beside politik); treat them as two loans.": "Kimi İtalyanca biçimlerin yerini sonradan Fransızcaları aldı (politika yanında politik); bunları iki ayrı alıntı sayın.",
    "Russian and Greek also have -a forms; the route may stay open.": "Rusça ve Rumcada da -a’lı biçimler vardır; izlenen yol açık kalabilir.",
    "Any hit before 1800 is an editor's sentence: komisyon \"1487\" is a bibliography in a modern edition.": "1800’den önceki her eşleşme metni yayıma hazırlayanın cümlesidir: “1487” tarihli görünen komisyon, yeni bir neşrin kaynakçasında geçer.",
    "Ottoman spelling was -siyon or -syon with س or ز; try both.": "Osmanlı yazımı س ya da ز ile -siyon veya -syon’du; ikisini de deneyin.",
    "müjde, jale and ejder are Persian.": "müjde, jale ve ejder Farsçadır.",
    "German and English can share the spelling (şnitzel, şort).": "Almanca ve İngilizce sözcükler de aynı yazımı paylaşabilir (şnitzel, şort).",
    "Check that the hit is not the modern editor's introduction.": "Eşleşmenin, metni yayıma hazırlayanın ön sözünden gelmediğini denetleyin.",
    "The Ottoman term (iştirakiyyun) may be older than the French loan.": "Osmanlı Türkçesindeki terim (iştirakiyyun) Fransızca alıntıdan daha eski olabilir.",
    "Origin = French; put Greek in the chain, not in the origin label.": "Köken Fransızcadır; Yunancayı köken etiketine değil, zincire yazın.",
    "The formula shows the author thought the word was new to readers, not that it is the first use.": "Kalıp, yazarın sözcüğü okurlar için yeni saydığını gösterir; ilk kullanım olduğunu göstermez.",
    "It also introduces dialect and jargon words.": "Ağız ve meslek sözcükleri de bu kalıpla tanıtılır.",
    "A hit before 1880 is a homograph or an editor.": "1880’den önceki bir eşleşme ya aynı yazılan başka bir sözcüktür ya da yayıma hazırlayanın kendi cümlesi.",
    "Reports typed later may carry later words: check that the page really dates from the year given.": "Sonradan daktilo edilmiş raporlarda daha geç sözcükler bulunabilir: sayfanın gerçekten o yıldan olduğunu denetleyin.",
    "örnek is disputed: Armenian ōrinak is attractive, but one standard dictionary does not commit itself.": "örnek tartışmalıdır: Ermenice ōrinak akla yakın görünür, ama temel sözlüklerden biri kesin konuşmaz.",
    "Direction can be the reverse: many Armenian dialect words are Turkish.": "Yön ters de olabilir: Ermenice ağızlardaki pek çok sözcük Türkçedir.",
    "Hungarian and Slavic share many of these words, so name the direct donor only with a source.": "Bu sözcüklerin çoğu Macarca ile Slav dillerinde ortaktır; doğrudan kaynak dili ancak bir yayına dayanarak söyleyin.",
    "kral ultimately goes back to the name of Charlemagne, but Turkish took it from Slavic (or Greek).": "kral, kökü Şarlman’ın (Karl) adına dayanan bir sözcüktür, ama Türkçe onu Slavcadan (ya da Rumcadan) aldı.",
    "A witness from before 1220 rules out a Mongol loan (batur is already in a runiform text, so bahadır is a returning word).": "1220’den önceki bir tanık Moğolca alıntı olasılığını ortadan kaldırır (batur runik bir metinde vardır; demek ki bahadır geri dönen bir sözcüktür).",
    "Persian may be the last step.": "Son adım Farsça olabilir.",
    "Early attestation is not proof of a Turkic root.": "Erken tanıklanma, kökün Türkçe olduğunu kanıtlamaz.",
    'uçmak "paradise" is not the verb uçmak "to fly".': "uçmak “cennet”, uçmak fiili değildir.",
    "Kent and acun have a gap before the 20th century: say so.": "Kent ve acun sözcüklerinin kayıtlarında 20. yüzyıldan önce uzun bir ara vardır: bunu belirtin.",
    'Report both dates and both senses. kamu was "all", now "the public".': "İki tarihi ve iki anlamı da verin. kamu eskiden “hep, bütün” demekti, bugün “halkın bütünü”.",
    "A dialect may have kept the word alive through the gap.": "Sözcük, yazılı kayıtların sustuğu dönemde bir ağızda yaşamış olabilir.",
    "Not suffixed: masal, misal, visal (Arabic).": "masal, misal, visal’deki -sal/-al ek değildir (Arapça).",
    "Before 1932 a -sal adjective is either an old dialect word or an editor.": "1932’den önceki -sal’lı bir sıfat ya eski bir ağız sözcüğüdür ya da metni yayıma hazırlayanın kendi cümlesindendir.",
    "danışman looks like a reform word, but the form is in a 1317 text, from Persian dānişmend reshaped by danış-.": "danışman devrim sözcüğü gibi görünür, ama biçim 1317 tarihli bir metinde vardır; Farsça dānişmend, danış- etkisiyle bu biçimi almıştır.",
    "kahraman, düşman and tercüman are old loans.": "kahraman, düşman ve tercüman eski alıntılardır.",
    "Cite the 1937 booklet as a witness, not as the inventor: üçgen is in a 1936 bulletin.": "1937 kitapçığını türeten değil, tanık olarak anın: üçgen 1936 tarihli bir bültende geçer.",
    "Similarity is not proof of intent. Look for a statement by the coiners.": "Benzerlik, niyetin kanıtı değildir. Sözcüğü türetenlerin bir açıklamasını arayın.",
    "A few candidates really are older dialect or Kipchak words.": "Birkaç aday gerçekten daha eski ağız ya da Kıpçakça sözcüklerdir.",
    "Several languages share the model, so name a direct one only with proof.": "Örnek alınan bileşik birkaç dilde ortaktır; doğrudan kaynağı ancak kanıtla söyleyin.",
    "Older calques exist in Ottoman with Arabic or Persian parts.": "Osmanlı Türkçesinde Arapça ya da Farsça ögelerle kurulmuş daha eski çeviri bileşikler de vardır.",
    "Date the modern sense separately from the form.": "Bugünkü anlamı biçimden ayrı tarihleyin.",
    "Dictionary-only witnesses should be labelled as proposals.": "Yalnızca sözlükte bulunan tanıkları öneri diye etiketleyin.",
    "Transcribed journals have modern introductions; check that the hit is in the article itself.": "Çeviri yazıyla yayımlanan dergilerin bugün yazılmış ön sözleri vardır; eşleşmenin yazının kendisinde olduğunu denetleyin.",
    "Give each word its own direct donor.": "Her sözcük için kendi doğrudan kaynağını verin.",
    "şurup: a return through French sirop, or an Arabic form with u, cannot be ruled out.": "şurup: Fransızca sirop üzerinden geri dönüş ya da u’lu Arapça bir biçim olasılığı göz ardı edilemez.",
    "An international word is not automatically a loan into Turkish.": "Bir sözcüğün uluslararası olması, Türkçeye alıntı olarak girdiği anlamına gelmez.",
    "Modern büfe-style kiosk and türban may be re-loans with a new sense.": "Bugünkü “büfe” anlamındaki kiosk ile türban, yeni anlamla geri alınmış olabilir.",
    "Never carry the modern sense back.": "Bugünkü anlamı eski metne yüklemeyin.",
    "Claim the shift only when two dated quotes show two senses.": "Anlam değişmesini ancak tarihli iki alıntı iki ayrı anlam gösterdiğinde ileri sürün.",
    "Record the donor sense and the Turkish sense as two separate claims.": "Kaynak dildeki anlamı ve Türkçedeki anlamı iki ayrı sav olarak kaydedin.",
    "The shift may be older than Turkish: check Persian before calling it Turkish.": "Anlam değişmesi Türkçeden eski olabilir: Türkçeye özgü demeden önce Farsçaya bakın.",
    "Short words are the worst: bar, ton, not, kod, gar.": "En çok kısa sözcükler yanıltır: bar, ton, not, kod, gar.",
    "Two real words may share a lemma: open two claims.": "Aynı yazılışı iki gerçek sözcük paylaşabilir: iki ayrı sav sunulmalıdır.",
    "If the explanation needs no earlier form and cites none, treat it as folk etymology.": "Açıklama daha eski bir biçime gerek duymuyor ve hiçbirini göstermiyorsa onu halk etimolojisi sayın.",
    "The reshaped form is still real: date it.": "Yeniden biçimlenen sözcük yine de gerçektir: onu tarihleyin.",
    'Warning signs: "beyit", "nüsha", "yüzyıl", page references, full modern syntax.': "Metnin özgün olmadığını düşündüren belirtiler: “beyit”, “nüsha”, “yüzyıl”, sayfa göndermeleri, bütünüyle bugünkü söz dizimi.",
    "Court-register editions mix transcription with modern summaries (regest).": "Kadı sicili yayımları çeviri yazıyı bugünkü özetlerle karışık verir.",
}

# Title and summary of each process in Turkish, written for readers. The first value is a mark of the study's own Turkish title
# and summary: when the study changes them, the page goes back to the study's text until this one is written again.
PROCESS = {
    "initial-b-to-v": ("418285a4", "Birkaç sözcükte söz başı b- > v- (bar > var)",
        "Eski Türkçedeki söz başı b-, Oğuzcada yalnızca var, var- ve ver- sözcüklerinde v-’ye dönüşmüştür. v- ile başlayan öteki sözcüklerde öncelikle alıntı olasılığı değerlendirilmelidir."),
    "initial-t-to-d": ("976ed38b", "Söz başında ötümlüleşme: t- > d- (til > dil)",
        "Söz başındaki t-, Oğuzcada pek çok sözcükte ötümlüleşerek d- olmuştur. Bu nedenle bugün d- ile başlayan Türkçe kökenli bir sözcük, 1300’den önceki metinlerde t-’li biçimiyle de aranmalıdır."),
    "initial-k-to-g": ("0447f013", "Söz başında ötümlüleşme: k- > g- (köz > göz)",
        "Söz başındaki k-, Oğuzcada ince ünlülerin önünde g-’ye dönüşmüştür. Arap harfli yazımda iki ses de ك ile gösterildiğinden, değişmenin tarihi yalnızca Osmanlı metinlerine dayanılarak saptanamaz."),
    "intervocalic-d-to-y": ("63db664a", "Ünlüden sonra d > y (adaq > ayak)",
        "Eski Türkçede ünlüden sonra gelen d, Türkiye Türkçesinde y’ye dönüşmüştür. Bu sese Hakasçada z, Yakutçada t, Çuvaşçada r karşılık gelir. Bu düzenli denklik, Türk dillerinin ortak söz varlığını belirlemede en güvenilir ölçütlerden biridir."),
    "final-g-loss": ("8f3ad478", "Çok heceli sözcüklerde son ses -g’nin düşmesi (sarıg > sarı)",
        "Bugün -ı, -i, -u ya da -ü ile biten pek çok ad ve sıfat, Eski Türkçede -g ile bitiyordu. Düşen bu ünsüz hem sondaki ünlüyü açıklar hem de eski metinlerde hangi biçimin aranacağını gösterir."),
    "postconsonantal-g-loss": ("1cf875a7", "Ünsüzden sonra g ve k’nin düşmesi (kulkak > kulak)",
        "kulak, yalan, eşek ve kazan- sözcükleri ile -an/-en sıfat-fiil eki, Eski Türkçedeki daha uzun biçimlerinden, söz içindeki g ya da k’nin düşmesiyle oluşmuştur."),
    "g-to-v-labial": ("575f24a2", "Yuvarlak ünlülerin yanında g > v (dög- > döv-)",
        "döv-, öv-, söv- ve güvercin sözcüklerindeki v, eski bir g’den gelişmiştir. g’li biçimlere Eski Anadolu Türkçesi metinlerinde ve Anadolu ağızlarında rastlanır."),
    "old-nasals": ("55fd1d2a", "Eski geniz ünsüzleri ŋ ve ñ’nin n, m ve y’ye dönüşmesi (teŋiz > deniz, qoñ > koyun)",
        "Türkiye Türkçesindeki kimi n’ler eski bir ŋ’den gelir. Bu ses Osmanlı yazımında ڭ ya da نك ile, metin yayımlarında ise ñ ile gösterilir; aramalarda üç yazım da denenmelidir."),
    "postvocalic-b-to-v": ("f52f2332", "Ünlüden sonra b > v (eb > ev, sub > su)",
        "ev, av, sev- ve yavuz sözcükleri runik harfli metinlerde b ile yazılmıştır. su sözcüğünde ise bu ünsüz sonradan tümüyle düşmüştür."),
    "labial-disharmony": ("e4b4c00f", "Yuvarlak ünlülerin düzleşmesi ve ünlü uyumu (kapu > kapı, altun > altın)",
        "degül, eyü, içün, altun ve demür, 14–18. yüzyıl metinlerinin olağan yazımlarıdır. Osmanlı dönemi tanıklarına ulaşmak için bu yuvarlak ünlülü biçimler de aranmalıdır."),
    "q-to-h": ("dad9ed01", "Birkaç sözcükte art damak q- > h- (qanï > hani)",
        "hani ve hangi, q-’li eski biçimlerden gelişmiştir. Değişme düzenli değildir, birkaç sözcükle sınırlıdır; bu nedenle h- ile başlayan Türkçe kökenli bir sözcüğün q-’li biçimi metinlerle tanıklanmalıdır. hatun ile kadın ayrı bir durumdur, çünkü hatun büyük olasılıkla alıntıdır."),
    "b-m-alternation": ("3c8df153", "Geniz ünsüzünden önce b- ~ m- nöbetleşmesi (ben ~ men, monçuk > boncuk)",
        "Kendisinden sonra n ya da ŋ gelen söz başı b-, m- ile nöbetleşebilir. Türkiye Türkçesinde çoğunlukla b-’li biçim yerleşmiştir."),
    "initial-y-loss": ("e35e8948", "Dar ünlülerin önünde y- düşmesi ve türemesi (yinçü > inci)",
        "inci, iğne ve ipek sözcüklerinin eski ya da doğu Türk dillerindeki biçimlerinde y- bulunur. ırak sözcüğünde ise tersi görülür: Karahanlıcada sözcüğün başında y- türemiştir."),
    "metathesis-prothesis": ("011539b0", "Göçüşme ve söz başında ünlü türemesi (samursak > sarımsak, rūza > oruç)",
        "Türkçe kökenli sözcükler r- ile başlamaz; kimi ünsüz dizilişleri de Türkçeye yabancıdır. Bu nedenle r- ile başlayan alıntıların başında ünlü türeyebilir, Türkçe kökenli sözcüklerde ise ünsüzler yer değiştirebilir."),
    "rhotacism-chuvash": ("406701c1", "Ortak Türkçe z, ş ile Çuvaşça r, l denkliği (öküz : văkăr)",
        "Ortak Türkçedeki z’ye Çuvaşçada r’nin karşılık gelmesi, sözcüğün Çuvaşça ile öteki Türk dillerinin ayrılmasından eski olduğunu gösterir. Bu denklik, ortak mirasın en güçlü kanıtlarından biridir."),
    "denominal-suffixes": ("67aff5eb", "Addan ad: -CI, -lI, -sIz, -lIk",
        "Bu dört ek 8. yüzyılda da işlekti; bu yüzden ek, sözcüğün yaşı konusunda bir şey söylemez. Yerli tabanlara da alıntı tabanlara da gelebilir."),
    "deverbal-ak-gak": ("030d0dfb", "Fiilden ad: -Ak, -GAk (bıçak, konak, durak, yatak)",
        "Ek, eylemin aracını ya da yerini adlandırır. Kökeni açıklamak için fiile bakılmalıdır: bıç- (bugün biç-) > bıçak, kon- > konak."),
    "deverbal-gi-gu": ("2088f73a", "Fiilden ad: -GI, -GU (bilgi, sevgi, görgü)",
        "Karahanlıcadaki bilgü ve sevgü, gereklilik bildiren sıfat-fiillerdir: “bilinecek”, “sevilecek”. sevgü 1330’da artık “sevgi” anlamında bir addır. Bu yüzden biçimle birlikte anlama da bakılmalıdır."),
    "deverbal-closed-suffixes": ("0c172c3a", "Fiilden ad ve sıfat: -Im, -In, -It, -(I)nç, -GIn (ölüm, akın, geçit, sevinç, yorgun)",
        "Eylem adı yapan bu kısa ekler erken dönemde işlekti, Osmanlı Türkçesinde işlekliğini yitirdi, dil devrimiyle yeniden canlandı."),
    "denominal-verbs": ("f907e7d1", "Addan fiil: -lA-, -sA-, -A- (başla-, susa-, gözle-)",
        "-la-, -sa- ve -a- ile biten pek çok Türkçe fiil bir addan türemiştir. Kökeni bulmak için ek ayrılmalı, geriye kalan ad araştırılmalıdır."),
    "reduplication-ideophones": ("cbab9aca", "Pekiştirme ve yansımalar (kapkara, gömgök, gürül gürül)",
        "kapkara ve gömgök, ilk hecenin yinelenip p, m, s ya da r ile kapatılmasıyla kurulur. gürül, horul gibi yansımalar CVCVl ya da CVCVr kalıbındadır ve çoğunlukla ikilenir. İki durumda da yabancı kaynak aranmaz."),
    "univerbation": ("3236af03", "Kaynaşan söz öbekleri (ne için > niçin, kahve altı > kahvaltı, âb-ı hayât > abıhayat)",
        "Kök ve eklerine ayrılamayan bir sözcük, kaynaşmış iki sözcük olabilir. Yan yana gelen ünlüler çoğu kez birleşme yerini gizler."),
    "final-devoicing": ("55914958", "Söz sonunda b, d, c > p, t, ç (kitâb > kitap)",
        "Osmanlı yazımı kaynak dildeki ünsüzü, 1928 alfabesi ise söyleyişi yansıtır. Yumuşak ünsüz, ünlüyle başlayan bir ek gelince geri döner: kitabı, derdi."),
    "epenthesis": ("a02fd46d", "Sözcük sonundaki iki ünsüzün arasında ünlü türedi (vakt > vakit, fikr > fikir)",
        "Ek aldığında ikinci ünlüsü düşen iki heceli adlar (vakit, vakti) çoğunlukla CaCC, CiCC ya da CuCC kalıbındaki Arapça adlardır."),
    "ayn-hamza": ("ae0cbf50", "Düşen ayın ve hemze, yan yana iki ünlü ya da hece kesintisi bıraktı (saat, şiir)",
        "Yan yana iki ünlü (saat, şiir, muallim) ya da arada ünsüz bulunmayan bir hece kesintisi, Arapça bir ayın ya da hemzeye işaret eder."),
    "broken-plurals": ("2c2a0be3", "Tekil gibi kullanılan Arapça kırık çoğullar (evlat, eşya, fukara)",
        "evlat, eşya, fukara ve evrak Arapçada çoğuldur. Türkçede tekil ad ya da topluluk adı olmuş, yeniden -lar alabilir duruma gelmiştir."),
    "participles": ("b69a03d5", "Sıfat-fiiller: mü-, meCCuC, CâCiC (müstakil, mektup, kâtip)",
        "Ünlülerin sırası, sözcüğün Arapça kökenini gösterir. mü- ile başlayan biçimler, meCCuC ve CâCiC, Türkçedeki Arapça sözcükleri en güvenilir biçimde tanıtan kalıplardır."),
    "verbal-nouns": ("8c64a952", "Mastarlar: teCCiC, iCCiCaC, istiCCaC (inkılap, istifade)",
        "Her kalıp, Arapçanın belirli bir fiil kalıbına (bâbına) aittir; bu yüzden kalıp, kökü de anlamın türünü de sezdirir."),
    "ta-marbuta": ("8d15ee4a", "Arapça -a(t), Türkçede -et/-at ya da -e/-a (ziyaret, ziyafet)",
        "Sondaki -t, sözcüğün Farsçadaki yazılı biçimiyle geldiğini gösterir. Aynı kökten -e’li ve -et’li çiftler çoğu kez anlamca ayrılmıştır."),
    "light-verbs": ("0e85f41e", "Alıntı ad + et-, eyle-, ol- ile kaynaşan fiiller (affet-, hisset-)",
        "Türkçe, yabancı fiilleri ad olarak alır ve et- ile fiilleştirir. Tek heceli adlar bu yardımcı fiille kaynaşır, sondaki ünsüz yeniden ikizleşir."),
    "ottoman-arabic-coinages": ("aebb6632", "Osmanlı Türkçesinde Arapça ögelerle türetilenler (tayyare, medeniyet, mefkûre)",
        "Arapça görünen her sözcük Arapçadan gelmez. 19. yüzyıl ile 20. yüzyıl başının yazarları, Fransızca kavramları karşılamak için Arapça köklerden sözcük türetmiştir."),
    "persian-suffixoids": ("1df2386f", "Farsça ikinci ögeler: -hane, -dar, -baz, -kâr, -gâh, -name",
        "Bu ögeler aslında Farsça sözcük ya da fiil gövdesidir. Osmanlı Türkçesinde ekleşerek Arapça, Türkçe ve Fransızca tabanlara gelmişlerdir; -hane ile kurulan pek çok sözcük Farsçada hiç yoktur."),
    "persian-prefixoids": ("9b4a02b2", "Farsça ön ögeler: bi-, na-, hem- (biçare, nahoş, hemşire)",
        "bi- “-siz”, na- “değil” ve hem- “aynı” kolayca ayrılır; geriye çoğu kez kendi başına tarihlenebilen bir sözcük kalır."),
    "persian-nativised": ("df9dfbec", "Türkçeleşen Farsça sözcükler (çorba, hafta, çarşı)",
        "En çok değişenler çarşı ve mutfak sözcükleridir. Köken araştırılırken önce Farsça ünsüzlere bakılmalıdır: ş > ç, hv- > h-."),
    "persian-mediation": ("6547e99f", "Farsça aracılığıyla başka dillerden gelenler (satranç, kâğıt, zümrüt)",
        "satranç, kâğıt, zümrüt ve tiryak; Hindistan, Yunanistan ya da Orta Asya kaynaklıdır, Türkçeye Farsça ya da Arapça üzerinden gelmiştir. Doğrudan kaynak ile ilk kaynak ayrı ayrı belirtilmelidir."),
    "greek-s-prothesis": ("0d34084e", "s + ünsüz önünde ünlü türedi (skala > iskele)",
        "Türkçe söz başında sk-, st-, sp- bulundurmaz. Başa gelen ı-/i-, çoğunlukla Rumca ya da İtalyancadan yapılmış eski bir sözlü alıntıyı gösterir. Kaynak dildeki biçim, bu ünlü atılarak aranmalıdır."),
    "greek-sea-wind": ("a4f959c1", "Rumcadan deniz, balık ve yel adları (lodos, poyraz, levrek)",
        "Kıyıya ilişkin bilgi Rumca konuşanlardan öğrenilmiştir. İpucunu -oz, -os, -ya, -it sesleriyle biten adlar ve konunun kendisi verir."),
    "greek-garden-house": ("bab60797", "Rumcadan bahçe, ev ve iş sözcükleri (kiraz, lahana, ırgat, kiremit)",
        "Bitki, yapı ve tarla işiyle ilgili birçok sözcük Anadolu Rumcasından gelmiştir. Bu sözcükler erken tarihli kadı sicillerinde ve mesnevilerde görülür, Eski Türkçede bulunmaz."),
    "greek-via-arabic": ("d25f64c9", "Arapça üzerinden gelen Yunanca bilim sözcükleri (felsefe, iklim, kanun)",
        "Bu bilim ve hukuk sözcüklerinin ünlü düzeni Arapça, kökü Yunancadır. Türkçenin doğrudan kaynağı Arapçadır; Yunanca bir basamak geridedir."),
    "italian-nautical": ("e969a525", "İtalyancadan gemicilik sözcükleri (alarga, iskandil, kalyon)",
        "Kadırga dilinin sözcükleri Venedik ve Ceneviz’den gelmiştir. Çoğunun tarihli tanığı, Kam’daki Lingua Franca sözlüğünde bulunur."),
    "italian-commerce": ("5f630b35", "İtalyancadan para, ticaret ve siyaset sözcükleri (poliçe, banka, politika)",
        "Fransızcadan önce Doğu Akdeniz’in ticaret dili İtalyancaydı. Fransızcada -e ile ya da ünsüzle biten sözcüğün Türkçede -a ile bitmesi bu dönemin izidir."),
    "french-yon": ("8e7d975c", "Fransızca -tion, -sion > -syon, -zyon (istasyon, komisyon)",
        "Türkçedeki en güvenilir köken ipuçlarından biridir: ek, Fransızca söyleyişi yansıtır. Geç tarihli birkaç örnek İngilizceden gelmiştir."),
    "french-respelling": ("7a69dc84", "Fransızca seslerin Türkçe yazımı (-eur > -ör, -age > -aj, ch > ş)",
        "Fransızca sözcükler duyulduğu gibi yazılmıştır: aktör, garaj, şoför, plaj. j harfi bulunan bir sözcük hemen her zaman Fransızca, değilse Farsça kökenlidir."),
    "french-learned-suffixes": ("ffde0712", "Fransızca yoluyla gelen bilim ve öğreti ekleri (-izm, -ist, -loji, -metre, -graf, -skop)",
        "Önce bilim sözcükleri (telgraf ve kilometre, 1860), ardından akım adları (1908 dolayları) gelmiştir. Ögeleri Yunanca ya da Latincedir, ama Türkçe sözcüğü Fransızcadan bütün olarak almıştır."),
    "introduction-formula": ("c5077448", "Yeni sözcüğü tanıtan kalıp (“... tabir olunur”, “denilir”)",
        "Osmanlı yazarları yeni bir nesneyi “X tabir olunur bir nevi Y” diye tanıtırdı. Bu kalıp arandığında sözcüğün erken kullanımlarına, çoğu kez tanımıyla birlikte ulaşılır."),
    "english-sport-tech": ("cebd0707", "İngilizceden gelen spor ve teknoloji sözcükleri (futbol, blucin, kompüter)",
        "İngilizce alıntılar geç bir katmandır: 1930’dan önce spor kulüpleri ve basın, 1950’lerde tüketim malları, 1960’ların sonundan bu yana bilişim."),
    "armenian": ("d9c21c7d", "Ermeniceden ev, zanaat ve argo sözcükleri (haç, moruk, örnek)",
        "Çoğu bölgesel kullanımda kalmıştır; edebî metinlerde pek görünmezler, başlıca kaynak ağız sözlükleridir."),
    "slavic-hungarian": ("fd796473", "Balkan dillerinden ve Macarcadan savaş, çiftlik ve ev sözcükleri (kral, vişne, varoş, soba)",
        "15–17. yüzyıllarda sınır boylarından, Güney Slav dillerinden ve Macarcadan unvanlar ile askerlik sözcükleri girmiştir. Rusça 19. yüzyılda birkaç sözcük daha eklemiştir."),
    "mongolic": ("a2f913d9", "Moğol yönetiminden ve savaşlarından kalanlar (nöker, noyan, kurultay)",
        "13. ve 14. yüzyıllar, siyasetle ilgili ince bir sözcük katmanı bırakmıştır. Moğolcadaki benzer sözcüklerin çoğu ise Türkçeden alınmıştır; asıl soru, alıntının hangi yönde olduğudur."),
    "inner-asian": ("535a1549", "İslam öncesinden İpek Yolu sözcükleri (kent, acun, tamu, uçmak)",
        "Soğdca, Çince ve Hint dillerinden sözcükler Eski Uygurcaya din ve ticaret yoluyla girmiştir. Bin yıldır kullanıldıkları için yerli sanılırlar."),
    "reform-revival": ("480425ce", "Yeniden canlandırılan eski sözcükler (tanık, konuk, kamu)",
        "Dil devrimi eski metinlerden ve ağızlardan sözcük almıştır. Bu sözcüklerin iki ayrı ömrü vardır: erken bir dönemden sonra kayıtlarda görünmez olur, 1930’larda çoğu kez yeni bir anlamla geri dönerler."),
    "reform-sal": ("a35ac4fd", "-sAl’lı sıfatlar (ulusal, siyasal, evrensel)",
        "Bu ek, Arapça sıfat yapan -î’nin yerini almıştır. kumsal gibi daha eski birkaç sözcük örnek olmuş, Fransızca -el/-al ile benzerliği yayılmasını kolaylaştırmıştır."),
    "reform-man-tay": ("9003b074", "-mAn ile görevli, -tAy ile kurum adları (öğretmen, danıştay)",
        "-man, şişman ve kocaman sözcüklerinde vardı; dil devriminde kişi adı yapan bir eke dönüştü. -tay ise kurultay sözcüğünden ayrılarak ek gibi kullanıldı."),
    "reform-geometry": ("c68f01a1", "İhtiyaca göre türetilen terimler (üçgen, uzay, taşıt)",
        "Geometri ve okul terimlerinin yılı, kimi zaman çıktığı kitapçık bile belirlenebilir: 1937 tarihli Geometri."),
    "reform-lookalikes": ("5f15af22", "Fransızcayı andıran yeni sözcükler (okul ~ école, genel ~ général)",
        "1935 kılavuzunda okul ve genel, école ve général ile yan yana verilir; oysa okulağ bir yıl önce ağızlardan derlenmiş sözcük olarak listelenmiştir. İki bilgi de belirtilmeli, kanıt olmadan biri seçilmemelidir."),
    "calque-compounds": ("ab295917", "Çeviri bileşikler (ön yargı, gökdelen, buzdolabı)",
        "Ögeleri Türkçe, arkasındaki kavram yabancıdır. Örnek alınan Fransızca ya da İngilizce sözcük ile nesnenin ortaya çıktığı on yıl araştırılmalıdır."),
    "failed-coinages": ("e4a4dab2", "Tutunamayan ya da anlam değiştiren öneriler (şarbay, saylav, uçak “havaalanı”)",
        "1935 kılavuzunda uçak “havaalanı”, sorun “sorumlu” karşılığıdır. Bir öneri yalnızca kendi tarihini gösterir; sözcüğün bugünkü anlamıyla kullanıldığını kanıtlamaz."),
    "pre-reform-purism": ("c69d6bed", "1932’den önceki özleştirme (kurultay 1910)",
        "Türkçe karşılıklar 1900’lerden beri tartışılıyordu. 1908–1928 arasındaki dergiler taranmadan bir sözcük TDK’ye mal edilmemelidir."),
    "doublets": ("a8e2d756", "Bir kaynak, iki yol (hazine ile mağaza, emir ile amiral)",
        "Aynı kök Türkçeye bir kez doğrudan Arapçadan, bir kez de Avrupa dilleri üzerinden gelebilir. Ortaya çıkan iki sözcük birbiriyle ilgisiz görünür."),
    "returning-words": ("8b6e0dd9", "Avrupa dillerinin Osmanlı Türkçesinden aldığı sözcükler (köşk > kiosk, yoğurt)",
        "kiosk, yogurt, türban ve sorbe Avrupa dillerine Osmanlı Türkçesinden geçmiştir. Avrupa’daki tarihleri buradaki Türkçe tanıklardan geçtir; alıntının yönünü de bu gösterir."),
    "native-semantic-shift": ("2637e8f6", "Anlamı değişen yerli sözcükler (yavuz, kamu)",
        "Bu sözcüklerde yanıltıcı olan biçim değil, anlamdır. yavuz yedi yüzyıl boyunca “kötü” demekti, sonradan övgü sözü oldu."),
    "arabic-semantic-drift": ("8ed30fc9", "Türkçede anlamı değişen Arapça sözcükler (misafir, müsaade, herif)",
        "misafir Arapçada “yolcu”, Türkçede “konuk” demektir; müsaade ise eskiden “yardım” anlamındayken “izin” olmuştur. Yalnızca Arapça sözlüğe bakmak yanıltır."),
    "homographs": ("eb92e21e", "Aynı yazılan ayrı sözcükler (kanuñ, kaptan, çatır, ayak)",
        "Alıntı sözcükler için gösterilen çok erken tanıklar çoğu kez başka bir sözcüktür. Bu çalışmada 1800’den önceye tarihlenen Fransızca sözcüklerin hemen hepsi ya aynı yazılan başka bir sözcük ya da yayıma hazırlayanın notu çıkmıştır."),
    "folk-etymology": ("4b23bc20", "Yanlış çözümlemeyle biçim değiştirenler (danışman, hoşaf, çapraz)",
        "Konuşanlar yabancı sözcükleri tanıdık ögelere benzetir: dānişmend, danış- fiilinin etkisiyle danışman olmuştur. Bir sözcüğe yakıştırılan akla yakın Türkçe açıklama, sınanması gereken bir savdır."),
    "editorial-layer-trap": ("38d7753e", "Eserin değil, yayıma hazırlayanın sözü",
        "Tarihli bir eserin yayımında giriş, özet ve not gibi yeni yazılmış, tarihsiz bölümler de bulunur. 15. yüzyıldan bir eserde rastlanan yeni bir sözcük çoğunlukla yayıma hazırlayana aittir."),
}


def process_tr(p: dict) -> tuple[str, str]:
    """Turkish title and summary of a process."""
    mark, title, summary = PROCESS.get(p["id"], ("", "", ""))
    now = hashlib.sha256((p["title_tr"] + "\n" + p["summary_tr"]).encode()).hexdigest()[:8]
    return (title, summary) if mark == now else (p["title_tr"], p["summary_tr"])


# Language names inside an origin chain, longest first. The study writes "Turkish" for today's form.
_LANGS = {
    "Old Anatolian": "Eski Anadolu Türkçesi", "Byzantine Greek": "Bizans Yunancası", "Common Turkic": "Ortak Türkçe",
    "South Slavic": "Güney Slav dilleri", "Middle Persian": "Orta Farsça", "Middle Chinese": "Orta Çince", "medieval Latin": "Orta Çağ Latincesi",
    "Arabic/Persian": "Arapça/Farsça", "Arabic and Persian": "Arapça ve Farsça", "Venetian and Italian": "Venedikçe ve İtalyanca",
    "Old Turkic": "Eski Türkçe", "Karakhanid": "Karahanlıca", "Mongolian": "Moğolca", "Hungarian": "Macarca", "Armenian": "Ermenice",
    "Sanskrit": "Sanskritçe", "Sogdian": "Soğdca", "Iranian": "İran dilleri", "Turkic": "Türk dilleri", "Chuvash": "Çuvaşça", "Chinese": "Çince", "Ottoman": "Osmanlıca",
    "Italian": "İtalyanca", "Persian": "Farsça", "English": "İngilizce", "Turkish": "Türkçe", "Arabic": "Arapça", "French": "Fransızca",
    "Greek": "Rumca", "Latin": "Latince",
}
_LANG_RX = re.compile(r"(?<!\w)(" + "|".join(re.escape(k) for k in sorted(_LANGS, key=len, reverse=True)) + r")(?!\w)")

_GLOSS = dict(p.split("=", 1) for p in """existent=var|give=vermek|go, arrive=varmak, gitmek|tongue=dil|four=dört|mountain=dağ|female=dişi|iron=demir|tooth=diş|eye=göz
come=gelmek|day, sun=gün, güneş|silver=gümüş|night=gece|foot=ayak|stature; clan=boy; soy|big=büyük|bear=ayı|tail=kuyruk|put=koymak|yellow=sarı|great=ulu|door=kapı
alive=diri|bitter; pain=acı|dead=ölü|sour=ekşi|ear=kulak|lie=yalan|donkey=eşek|earn, win=kazanmak|praise=övmek|beat=dövmek|pigeon=güvercin|cold=soğuk|curse=sövmek|sea=deniz
pig=domuz|new=yeni|to me=bana|sheep=koyun|which=hangi|water=su|house=ev|hunt=av|bad=kötü|stern, resolute=sert, kararlı|gold=altın|not=değil|good=iyi|self=kendi|for=için
where=hani|lady, woman=hanım, kadın|I=ben|bead=boncuk|this (acc.)=bunu|pearl=inci|needle=iğne|far=ırak|silk=ipek|rain=yağmur|fast=oruç|garlic=sarımsak|ox=öküz|girl=kız
winter=kış|star=yıldız|two=iki|twin=ikiz|horn=boynuz|writing=yazı|scribe=yazıcı|horse=at|rider=atlı|grief, want=sıkıntı, yokluk|without want=sıkıntısız|beauty=güzellik
beautiful=güzel|cut=biçmek, kesmek|knife=bıçak|stop, stand=durmak|stopping place=durak|lie down=yatmak|lair, bed=in, yatak|to be loved=sevilecek|love=sevgi|know=bilmek
knowledge=bilgi|see=görmek|experience, manners=deneyim, terbiye|die=ölmek|death=ölüm|rejoice=sevinmek|joy=sevinç|pass=geçmek|ford, pass=geçit|flow=akmak|stream; raid=akıntı; akın
go astray=yoldan çıkmak|wild, lost=yolunu şaşırmış|tire=yormak|tired=yorgun|be thirsty=susamak|watch=gözlemek|head=baş|begin, lead=başlamak, baş olmak|pitch black=kapkara
deep blue=gömgök|bright blue=masmavi|for what=ne için|with this=bununla|thus=böyle|the day after Sunday=pazardan sonraki gün|food taken before coffee=kahveden önce yenen
water of life=yaşam suyu|what God has willed=Tanrı’nın dilediği|book=kitap|trouble=dert|written=yazılmış|letter=mektup|colour=renk|time=vakit|idea=fikir|life=yaşam
turn, era=dönüş, çağ|hour, clock=saat|meaning=anlam|help=yardım|permission=izin|child=çocuk|thing=şey|goods=eşya|poor=yoksul|leaf=yaprak|documents=belgeler
standing alone=tek başına duran|separate=ayrı|traveller=yolcu|guest=konuk|turning over=altüst olma|revolution=devrim|independence=bağımsızlık|benefit=yararlanma|need=gereksinim
translation=çeviri|visit=ziyaret|feast=şölen|pardon=bağışlama|forgive=bağışlamak|feeling=duygu|feel=duymak|return, refusal=geri çevirme|reject=geri çevirmek|urban=kentli
civilisation=uygarlık|nationality=ulusal kimlik|think=düşünmek|ideal=ülkü|flying (f.)=uçan (dişil)|aeroplane=uçak|hospital=hastane|treasurer=hazine görevlisi|standard-bearer=bayrak taşıyan
who plays with life=canıyla oynayan|acrobat=akrobat|juggler=el çabukluğu gösteren|without remedy=çaresiz|helpless=çaresiz|unmanly=yiğit olmayan|coward=korkak|of one milk=aynı sütten
nurse=hastabakıcı|unpleasant=hoş olmayan|soup=çorba|seven=yedi|week=hafta|four sides=dört yan|market=çarşı|master=efendi|teacher=öğretmen|foot-cover=ayak örten|shoe=ayakkabı
chess=satranç|paper=kâğıt|antidote=panzehir|addict=bağımlı|emerald=zümrüt|landing place=iskele|chair=iskemle|oyster=istiridye|scorpion fish=iskorpit|south wind=güney yeli
north-east wind=kuzeydoğu yeli|sea bass=levrek|harbour=liman|storm=fırtına|lobster=ıstakoz|day labourer=gündelikçi|roof tile=kiremit|cherry=kiraz|cabbage=lahana|church=kilise
philosophy=felsefe|clime=iklim|law=yasa|oil lamp=kandil|stay clear=açıkta dur|galleon=kalyon|compass=pusula|barrel=varil|deck=güverte|bill of exchange; policy=ödeme senedi; sigorta belgesi
politics=siyaset|factory=fabrika|company=şirket|bank=banka|station=istasyon|blood pressure=kan basıncı|actor=oyuncu|driver=sürücü|blackmail=şantaj|fireplace=şömine|lampshade=abajur
rally=toplantı, gösteri|cross=haç|beard=sakal|old man=yaşlı adam|vegetable, beet=sebze, pancar|beet=pancar|model=örnek|example=örnek|king=kral|sour cherry=vişne|governor=vali
band=silahlı topluluk|suburb=dış mahalle|room=oda|stove=soba|companion=yoldaş|retainer=maiyetteki asker|lord=bey|commander=komutan|hero=yiğit|town=kent|world=dünya|paradise=cennet
hell=cehennem|standard=sancak|all=hep, bütün|the public=halkın bütünü|witness=tanık|dwelling=konut|nation=ulus|national=ulusal|universe=evren|universal=evrensel|sand=kum
sandy place=kumluk yer|fit=uymak|docile=uysal|teach=öğretmek|choose=seçmek|voter=seçmen|consult=danışmak|settle accounts=hesaplaşmak|three=üç|triangle=üçgen|quadrilateral=dörtgen
extend=uzamak|space=uzay|carry=taşımak|vehicle=taşıt|sign=işaret|sign, indication=işaret, gösterge|mental image=zihindeki görüntü|fore=ön|judgement=yargı|sky=gök|piercer=delen
ice=buz|cupboard=dolap|information=bilgi|counter=sayan|fly=uçmak|airfield=havaalanı|ask=sormak|responsible=sorumlu|problem=mesele, problem|mayor=belediye başkanı|elect=seçmek
deputy=milletvekili|assembly=meclis|messenger, prophet=elçi, peygamber|interpreter=çevirmen|treasury=hazine|store=dükkân|admiral=amiral|drink=içecek|syrup=şurup|sweet drink=tatlı içecek
stern, brave=sert, yiğit|all, everyone=hep, herkes|word, message=söz, haber|thesis=sav|fellow-worker=iş arkadaşı|companion, rival=yoldaş, rakip|bloke=adam|reading of outward signs=dış görünüşten anlam çıkarma
dress=giyim|your blood=senin kanın|robe=üst giysisi|captain=gemi kaptanı|cup=kadeh|tent=çadır|crack=çatırdama sesi|learned=bilgili|sweet water; stewed fruit=hoş su; komposto
stewed fruit=meyve kompostosu|left and right=sol ve sağ|crosswise=çaprazlama""".replace("\n", "|").split("|"))

# Chains whose English is more than language names and meanings
_CHAIN = {
    'Karakhanid eşgek (beside eşek) > Turkish eşek "donkey"': "Karahanlıca eşgek (yanında eşek) > Türkçe eşek",
    'Karakhanid soğık/soğuk > soğuk, dialect and old sovuk "cold"': "Karahanlıca soğık/soğuk > soğuk; ağızlarda ve eskiden sovuk",
    'Old Turkic qañu > Karakhanid kayu "which"; Turkish hangi comes from the related kanı, kangı': "Eski Türkçe qañu > Karahanlıca kayu “hangi”; Türkçe hangi, bununla ilgili kanı, kangı biçimlerinden gelir",
    'Old Turkic qatun > ḫatun; Turkish hatun beside kadın "lady, woman"': "Eski Türkçe qatun > ḫatun; Türkçede hatun yanında kadın",
    'Old Turkic ïraq > Turkish ırak "far"; Karakhanid adds y-': "Eski Türkçe ïraq > Türkçe ırak; Karahanlıcada başa y- gelir",
    'ipek "silk", written ypac in the Codex Cumanicus': "ipek, Codex Cumanicus’ta ypac diye yazılır",
    'yağmur ~ yamgur "rain": two orders side by side': "yağmur ~ yamgur: iki ses dizilişi yan yana",
    'Iranian rōza "fast" > oruç with a prothetic vowel': "İran dillerinden rōza “oruç” > başına ünlü eklenerek oruç",
    'Karakhanid samursak ~ sarmusak > Turkish sarımsak "garlic": two orders in one 11th-century dictionary': "Karahanlıca samursak ~ sarmusak > Türkçe sarımsak: 11. yüzyıldan tek bir sözlükte iki ses dizilişi",
    'bil- "know" + -gü; modern bilgi "knowledge"': "bil- “bilmek” + -gü; bugün bilgi",
    'kör- "see" + -gü; modern görgü "experience, manners"': "kör- “görmek” + -gü; bugün görgü “deneyim, terbiye”",
    'ma-s + mavi (Arabic base) "bright blue"': "ma-s + mavi (taban Arapça)",
    "ideophone for a roaring sound (here of fire)": "gürleme sesini yansılayan sözcük (burada ateşin sesi)",
    "ideophone for snoring": "horlama sesini yansılayan sözcük",
    'Arabic awlād, plural of walad "child" > Turkish evlat (singular)': "Arapça awlād, walad “çocuk” sözcüğünün çoğulu > Türkçe evlat (tekil)",
    'Arabic ašyāʾ, plural of šayʾ "thing" > Turkish eşya "goods"': "Arapça ašyāʾ, šayʾ “şey” sözcüğünün çoğulu > Türkçe eşya",
    'Arabic fuqarāʾ, plural of faqīr "poor" > Turkish fukara (also singular)': "Arapça fuqarāʾ, faqīr “yoksul” sözcüğünün çoğulu > Türkçe fukara (tekil de olur)",
    'Arabic awrāq, plural of waraqa "leaf" > Turkish evrak "documents"': "Arapça awrāq, waraqa “yaprak” sözcüğünün çoğulu > Türkçe evrak “belgeler”",
    'coined on the root f-k-r "think" > mefkûre "ideal"': "f-k-r “düşünmek” kökünden türetildi > mefkûre “ülkü”",
    'hasta + hane > hastahane > hastane "hospital" (Ottoman formation)': "hasta + hane > hastahane > hastane (Osmanlı Türkçesinde kuruldu)",
    'Persian ham-šīra "of one milk", sister > Turkish hemşire "nurse"': "Farsça ham-šīra “aynı sütten”, kız kardeş > Türkçe hemşire “hastabakıcı”",
    'Latin scala > Byzantine Greek skála, cf. Venetian and Italian scala > Turkish iskele "landing place"': "Latince scala > Bizans Yunancası skála, krş. Venedikçe ve İtalyanca scala > Türkçe iskele",
    'Greek kerásion, directly or through Arabic karaz > Turkish kiraz "cherry"': "Rumca kerásion, doğrudan ya da Arapça karaz üzerinden > Türkçe kiraz",
    'Latin candela > Greek kandíli > Turkish kandil "oil lamp", directly or through Arabic qindīl': "Latince candela > Rumca kandíli > Türkçe kandil, doğrudan ya da Arapça qindīl üzerinden",
    'Byzantine Greek varéli(on), cf. Italian barile > Turkish varil "barrel"': "Bizans Yunancası varéli(on), krş. İtalyanca barile > Türkçe varil",
    '"poliçe ta‘bîr olunur" in a court register': "bir kadı sicilinde “poliçe ta‘bîr olunur”",
    "English computer > kompüter, later replaced by bilgisayar": "İngilizce computer > kompüter; yerini sonradan bilgisayar aldı",
    'Armenian moruk\' "beard" > Turkish slang moruk "old man"': "Ermenice moruk' “sakal” > Türkçe argoda moruk “yaşlı adam”",
    'perhaps Armenian ōrinak "model" > Turkish örnek "example"': "belki Ermenice ōrinak “örnek” > Türkçe örnek",
    "Mongolian qurilta > kurultay, revived 1910": "Moğolca qurilta > kurultay, 1910’da yeniden canlandırıldı",
    'Old Anatolian kamu "all" > modern kamu "the public"': "Eski Anadolu Türkçesi kamu “hep, bütün” > bugün kamu “halkın bütünü”",
    'Karakhanid konuk "guest" > revived beside misafir': "Karahanlıca konuk > misafir sözcüğünün yanı sıra yeniden kullanıma sokuldu",
    'Old Turkic tanuk > tanık "witness", revived beside şahit': "Eski Türkçe tanuk > tanık, şahit sözcüğünün yanı sıra yeniden kullanıma sokuldu",
    'listed in 1934 from Uyghur, used in 1935 for mesken "dwelling"': "1934’te Uygurcadan alınarak listelendi, 1935’te mesken karşılığı kullanıldı",
    'ulus "nation" + -(s)al, for millî "national"': "ulus + -(s)al, millî karşılığı",
    'evren "universe" + -sel, for cihanşümul "universal"': "evren + -sel, cihanşümul karşılığı",
    'kum "sand" + -sal "sandy place", nearly three centuries before the reform': "kum + -sal, dil devriminden yaklaşık üç yüzyıl önce",
    'uy- "fit" + -sal "docile", before the reform': "uy- + -sal, dil devriminden önce",
    'öğret- "teach" + -men, for muallim': "öğret- + -men, muallim karşılığı",
    'seç- "choose" + -men, for müntehip "voter"': "seç- + -men, müntehip karşılığı",
    'danış- "consult" + -tay, for Şûrâ-yı Devlet': "danış- + -tay, Şûrâ-yı Devlet karşılığı",
    'sayış- "settle accounts" + -tay, for Divan-ı Muhasebat': "sayış- “hesaplaşmak” + -tay, Divan-ı Muhasebat karşılığı",
    'kamu "all" + -tay, a name for the Assembly': "kamu “hep, bütün” + -tay, Meclis’in adı",
    'üç "three" + -gen, for müselles "triangle"': "üç + -gen, müselles karşılığı",
    "okulağ (1934, claimed from dialect: oku- + -lağ) > okul (1935), printed beside French école": "okulağ (1934; ağızlardan alındığı söylendi: oku- + -lağ) > okul (1935), 1935 kılavuzunda karşısına Fransızca école yazıldı",
    "new word for umumî, printed beside French général": "umumî için yeni sözcük; 1935 kılavuzunda karşısına Fransızca général yazıldı",
    'im "sign" + -ge: "sign, indication" in 1935 (emare, remz); "mental image" by 1945': "im “işaret” + -ge: 1935’te “işaret, gösterge” (emare, remz); 1945’te “zihindeki görüntü”",
    'ön "fore" + yargı "judgement", on French préjugé': "ön + yargı, Fransızca préjugé örnek alınarak",
    'gök "sky" + delen "piercer", on skyscraper': "gök + delen, İngilizce skyscraper örnek alınarak",
    'buz "ice" + dolap "cupboard", perhaps on English icebox': "buz + dolap, belki İngilizce icebox örnek alınarak",
    'bilgi "information" + sayar "counter", for kompüter': "bilgi + sayar, kompüter karşılığı",
    'uç- "fly" + -ak: "airfield" in 1935, "aeroplane" by 1945': "uç- + -ak: 1935’te “havaalanı”, 1945’te bugünkü anlamıyla: “tayyare”",
    'sor- "ask" + -un: "responsible" in 1935, now "problem"': "sor- + -un: 1935’te “sorumlu”, bugün “mesele, problem”",
    'şar "town" + bay "lord", for belediye reisi "mayor"': "şar “kent” + bay “bey”, belediye reisi karşılığı",
    'sayla- "elect", for mebus "deputy"': "sayla- “seçmek”, mebus karşılığı",
    'proposed for meclis "assembly" in 1910': "1910’da meclis karşılığı önerildi",
    'Karakhanid yalawaç "messenger, prophet" > proposed for mebus "deputy" in 1910': "Karahanlıca yalawaç “elçi, peygamber” > 1910’da mebus karşılığı önerildi",
    'listed in 1928 and 1929 for tercüman "interpreter"': "1928 ve 1929’da tercüman karşılığı listelendi",
    'Old Turkic sab/sav "word, message" > revived as sav "thesis"': "Eski Türkçe sab/sav “sözcük, haber” > “tez” anlamıyla yeniden canlandırıldı",
    'kanuñ "your blood" in 1317, not kānūn "law"': "1317’de kanuñ “senin kanın”; kānūn “yasa” değil",
    'kaptan, a form of kaftan "robe" (Persian xaftān), not kaptan "captain" (Italian)': "kaftan’ın bir biçimi olan kaptan (Farsça xaftān); gemi kaptanı (İtalyanca) değil",
    'ayak "cup" in the Kutadgu Bilig, not ayak "foot" (adak)': "Kutadgu Bilig’de ayak “kadeh”; organ adı olan ayak (adak) değil",
    'çatır "tent" in 1312, not çatır "crack"': "1312’de çatır “çadır”; çatırdama sesi değil",
    'Persian dānišmand "learned" > danışman under the influence of danış- "consult"': "Farsça dānišmand “bilgili” > danış- fiilinin etkisiyle danışman",
    "modern bibliography inside an edition of a 1487–88 poem": "1487–88 tarihli bir şiirin neşrindeki bugünkü kaynakça",
    "caption by the modern editor in the same edition": "aynı neşirde, yayıma hazırlayanın yazdığı resim altı",
    "manuscript description by the modern editor of a 15th-century divan": "15. yüzyıldan bir divanda, yayıma hazırlayanın yazma tanıtımı",
    "modern introduction to a 1908 newspaper edition": "1908 gazetesinin yeni yayımına günümüzde yazılmış ön söz",
    'Chinese dú (Middle Chinese dowk) > tuγ > tuğ "standard"': "Çince dú (Orta Çince dowk) > tuγ > tuğ “sancak”",
    'pazar + ertesi "the day after Sunday"': "pazar + ertesi",
    '"mikroskop denilir"': "“mikroskop denilir”",
}

_WORK = [
    (r"^Inscription of (.+)$", r"\1 yazıtı"), (r"\binscription, west side\b", "yazıtı, batı yüzü"), (r"\binscription\b", "yazıtı"),
    (r"\(newspaper, ", "(gazete, "), (r"\(newspaper\)", "(gazete)"), (r"\(magazine, ", "(dergi, "), (r"\(magazine\)", "(dergi)"),
    (r"\bvol\. (\d+)", r"\1. cilt"), (r"\bed\. ", "haz. "), (r"\bBudapest manuscript\b", "Budapeşte yazması"), (r"\bBursa manuscript\b", "Bursa yazması"),
    (r"\bLeningrad manuscript\b", "Leningrad yazması"), (r"\bmanuscript\b", "yazması"), (r"\bGülistān translation\b", "Gülistan çevirisi"),
    (r"\bindex of words\b", "sözcük dizini"), (r"^Law codes of Mehmed II\b", "Fatih Sultan Mehmed kanunnameleri"), (r"\(Budapest 1880\)", "(Budapeşte 1880)"),
    # authors and stones by the names they carry in Turkish
    (r"^Maḥmūd al-Kāšġarī, Dīvānu Luġāti’t-Türk", "Kâşgarlı Mahmud, Dîvânu Lugâti’t-Türk"), (r"^Maḥmūd b\. Ḳāḍī-i Manyās\b", "Mahmûd b. Kâdî-i Manyâs"),
    (r"^Abū Ḥayyān, Kitābu’l-İdrāk li-Lisāni’l-Atrāk", "Ebû Hayyân, Kitâbu’l-İdrâk li-Lisâni’l-Etrâk"), (r"^Yūnus Emre, Dīvān\b", "Yunus Emre, Dîvân"),
    (r"^Rabġūzī, Ḳıṣaṣü’l-Enbiyā\b", "Rabgûzî, Kısasü’l-Enbiyâ"), (r"^Yazıcızâde ʿAlī, Tevārīḫ-i Āl-i Selçūḳ\b", "Yazıcızâde Ali, Tevârîh-i Âl-i Selçuk"),
    (r"^Mesʿūd b\. Aḥmed, Süheyl ü Nev-bahār\b", "Mesûd b. Ahmed, Süheyl ü Nev-bahâr"),
    (r"^Altyn-Kol\b", "Altın Köl"), (r"^Kül Tegin\b", "Köl Tigin"), (r"^Küli Čor\b", "Küli Çor"), (r"^El Etmiš Bilge Kagan \(Moyun Čor\)", "El Etmiş Bilge Kağan (Moyun Çor)"),
]


def quotes(s: str) -> str:
    """Typographic quotes and arrows, without the non-breaking hyphens that share._tq puts before a suffix."""
    return share._tq(s).replace(" > ", " → ").replace("\u2011", "-")


def _gloss_tr(m: re.Match[str]) -> str:
    return f'“{_GLOSS[m.group(1)]}”' if m.group(1) in _GLOSS else m.group(0)


def chain_tr(chain: str, lemma: str) -> str | None:
    """The origin chain in Turkish, or None when some of its wording has no Turkish yet.
    A meaning that only repeats the word itself (deniz “deniz”) is left out."""
    if chain in _CHAIN:
        return quotes(_CHAIN[chain])
    if any(g not in _GLOSS and " olunur" not in g and " denilir" not in g for g in re.findall(r'"([^"]+)"', chain)):
        return None
    out = re.sub(r'"([^"]+)"', _gloss_tr, chain)
    out = _LANG_RX.sub(lambda m: _LANGS[m.group(1)], out)
    if chain.startswith("Greek ") and "> Arabic" in chain:       # learned words of ancient Greek, not of the Greek spoken beside Turkish
        out = out.replace("Rumca ", "Yunanca ", 1)
    word = lemma.rstrip("-")
    out = re.sub(r"([^\W\d_]+)- “(\1)m[ae]k”", r"\1-", out)        # öl- “ölmek” says nothing new
    out = re.sub(r"([^\s>]+) “([^”]+)”", lambda m: m.group(1) if m.group(2) in (m.group(1), word, word + "mak", word + "mek") else m.group(0), out)
    return quotes(out)


def split_chain(chain: str) -> tuple[str, str]:
    """(language, older form) at the start of a chain, for a card: `Old Turkic köz > …` gives ("Old Turkic", "köz").
    A chain that is not of that kind gives two empty strings."""
    parts = chain.split(" > ")
    if len(parts) > 1:
        for part in parts[:-1]:
            s = re.sub(r'\s*"[^"]*"', "", part)
            s = re.sub(r"\s+\([^)]*\)", "", s)
            s = re.sub(r"^\([A-Z][^)]*\)\s*~\s*", "", s).replace("perhaps ", "")      # `(Turkic batur) ~ Mongolian baγatur`
            if s.startswith("coined "):
                continue
            m = _LANG_RX.match(s)
            lang = m.group(1) if m else ""
            form = re.sub(r"\s+", " ", _LANG_RX.sub("", re.split(r"[,:;]", s[len(lang):].strip())[0])).strip()
            if form and "Latin" not in lang:        # Latin stands behind the language that gave the word
                return lang, form
        return "", ""
    if " + " in chain:
        s = re.sub(r"\s+\([A-Z][^)]*\)", "", re.sub(r'\s*"[^"]*"', "", chain))      # `ma-s + mavi (Arabic base)`
        return "", re.sub(r"\s+", " ", _LANG_RX.sub("", re.split(r"[,:;]", s)[0])).strip()
    return "", ""


def lang_tr(name: str) -> str:
    return _LANGS.get(name, name)


def work_tr(title: str) -> str:
    for rx, to in _WORK:
        title = re.sub(rx, to, title)
    return title


_COGNATE_LANG = {"Old Turkic": "Eski Türkçe", "Karakhanid": "Karahanlıca", "Chuvash": "Çuvaşça", "Yakut": "Yakutça"}


def cognates(note: str) -> tuple[str, str]:
    """(Turkish, English) for a dictionary's list of related forms: the languages with one or two forms each.

    Its sigla, sense numbers and the forms that carry another meaning are left to the entry itself."""
    out: list[tuple[str, list[str]]] = []
    for part in re.split(r"[;,]\s*(?=(?:Old Turkic|Karakhanid|Chuvash|Yakut) )|;\s*", re.sub(r"\([^();]*(\)|;|$)", lambda m: " " if m.group(1) == ")" else ";", note)):
        lang = next((x for x in _COGNATE_LANG if part.strip().startswith(x + " ")), "")
        if lang:
            out.append((lang, []))
            part = part.strip()[len(lang):]
        if not out:
            continue
        for item in re.split(r",\s*", part.split("<")[0]):
            form = re.sub(r"\s+[\dq]\b", "", " " + item).strip()
            if form and " " not in form and not re.search(r"['\d\u0400-\u04ff]", form) and not any(f.startswith(form) for f in out[-1][1]):
                out[-1][1].append(form)
    rows = [(lang, forms[:2]) for lang, forms in out if forms]
    return ("; ".join(f"{_COGNATE_LANG[a]} {', '.join(f)}" for a, f in rows), "; ".join(f"{a} {', '.join(f)}" for a, f in rows))
