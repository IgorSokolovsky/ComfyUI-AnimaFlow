"""Spot text the fixed rules cannot read: they only understand English."""
import re
import unicodedata

from .normalize import normalize, visible

_COMMON = set("""
a about above across act after again against age ago all alone along already also always am among an and
angry another answer any anyone anything are area arm around arrive art as ask asleep at away baby back bad
bag ball band bank bar bath be bear beat beautiful became because become bed been before began begin behind
being believe below beside best better between big bird bit black blood blue board boat body book born both
bottom box boy bread break bright bring broke brother brought brown build burn bus business busy but buy by
cafe call came camera can car care carry case cat catch cause cell center chair chance change character chase
check child children choose church city class clean clear climb clock close cloud coat coffee cold color come
company cook cool corner cost could count country couple course court cover crew cross crowd cry cup cut dad
dance danger dark daughter day dead deal dear death decide deep desk detail did die different dinner direct
do doctor does dog done door doubt down draw dream dress drink drive drop dry during each early earth east
easy eat edge eight either else empty end enemy enough enter episode escape even evening ever every everyone
everything exit eye face fact fall false family far farm fast father fear feel feet fell felt few field fight
figure fill film final find fine finger finish fire firm first fish five fix flat floor flower fly follow food
foot for force forest forget form forward found four free fresh friend from front full fun funny future game
garden gate gave get gift girl give glad glass go goes gold gone good goodnight got grass gray great green
grew ground group grow guard guess gun guy had hair half hall hand hang happen happy hard has hat hate have
he head hear heard heart heat heavy held help her here hero herself hide high hill him himself his hit hold
hole home hope horse hospital hot hotel hour house how however huge human hundred hurry hurt husband i ice
idea if important in inside instead into iron is island it its itself job join joke journey joy jump just keep
kept key kick kid kill kind king kiss kitchen knee knew knife knock know lady lake land language large last
late later laugh law lay lead leaf learn least leave led left leg less lesson let letter level lie life lift
light like line lip list listen little live local lock long look lose lost lot loud love low luck lunch
machine made mail main make man many map mark market marry matter may maybe me meal mean meet meeting memory
men message met middle might mile milk mind mine minute miss mistake mom moment money month moon more morning
most mother mountain mouth move movie much music must my myself name narrow near neck need neighbor neighbour
neon never new news next nice night nine no nobody noise none noon nor north nose not note nothing notice now
number nurse of off offer office often oh old on once one only onto open or order other others our out outside
over own page pain paint pair paper parent park part party pass past path pay peace pen people perhaps person
phone photo pick picture piece place plan plane plant play please pocket point police pool poor port position
possible post power present pretty price problem promise proud pull push put queen question quick quiet quite
race radio rain raise ran rather reach read ready real reason receive record red remember rent reply report
rest return rich ride right ring rise river road rock roof room root rope rose round row rule run rush sad
safe said sail sale salt same sand sat save saw say scared scene school sea search season seat second secret
see seem seen sell send sense sent serve set seven several shadow shake shall shape share sharp she sheet
shelf ship shirt shoe shop short shot should shoulder shout show shut sick side sight sign silence silent
silver simple since sing sir sister sit site six size sky sleep slow small smile smoke snow so soft soil sold
soldier some someone something sometimes son song soon sorry sound south space speak special speed spend spoke
spot spring square stage stair stand star start state station stay steal step stick still stone stood stop
store storm story straight strange street strong student study such sudden suddenly sugar suit summer sun
suppose sure surprise sweet swim table tail take talk tall taste taught tea teach teacher team tear tell ten
tent test than thank that the their them themselves then there these they thick thin thing think third this
those though thought thousand three through throw tie time tiny tired title to today together told tomorrow
tone tonight too took tool tooth top total touch toward town track trade train travel tree trial trip trouble
truck true trust truth try turn twelve twenty twice two type uncle under understand unit until up upon us use
usual valley very view village visit voice wait wake walk wall want war warm was wash waste watch water wave
way we weak wear weather wedding week weight welcome well went were west wet what wheel when where whether
which while white who whole whom whose why wide wife wild will win wind window wine wing winter wire wise wish
with within without woman women won wonder wood word work worker world worry worse worst would write wrong
wrote yard year yellow yes yesterday yet you young your yourself
""".split())

# Frequent words of other Latin-script languages that are not also common English words.
_FOREIGN = set("""
el los las una unos con por para pero esta este como muy sus ella ellos le les des du une est avec pour dans
sur pas qui que mais elle ils der das und ist ein eine nicht mit auf zu ich sie er wir het een niet voor van
zijn il lo gli che non per sono anche della uma nao com ela ele jest nie czy sie yang dan dengan untuk och
att det som inte ve bir bu
""".split())


def _known(word):
    for candidate in (word, word.rstrip("s"), re.sub(r"(?:ed|ing|es|ly|er)$", "", word),
                      re.sub(r"(?:ed|ing)$", "e", word)):
        if candidate in _COMMON:
            return True
    return False


def _mixed_scripts(word):
    """A look-alike letter from another alphabet inside an English-looking word."""
    latin = [unicodedata.name(ch, "").startswith("LATIN") for ch in word]
    return any(latin) and not all(latin)


def unreadable(text):
    """True when the text is substantially in a script or language the fixed rules cannot read."""
    foreign_letters = sum(
        1 for ch in visible(text)
        if ch.isalpha() and not unicodedata.name(ch, "").startswith("LATIN"))
    if foreign_letters >= 2 or any(_mixed_scripts(w) for w in re.findall(r"[^\W\d_]+", visible(text))):
        return True
    words = re.findall(r"[a-z]+(?:'[a-z]+)?", normalize(text))
    words = [word.split("'")[0] for word in words]
    if len(words) < 2:
        return False
    known = sum(1 for word in words if _known(word))
    markers = sum(1 for word in words if word in _FOREIGN)
    if markers >= 2 and markers * 5 >= len(words):
        return True
    if len(words) < 4:
        return known == 0
    return known / len(words) < 0.25
